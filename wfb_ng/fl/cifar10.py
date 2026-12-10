"""Fixed CIFAR-10 synchronous FedAvg reference computation.

The host owns model delivery, update collection, and round progression.  This
module owns only CIFAR-10 validation, local PyTorch computation, telemetry
payloads, and sample-count-weighted aggregation.
"""
from collections.abc import Mapping
import io
import math
import os
from pathlib import Path
import re
import tempfile
import time

import torch

from . import cifar10_model as _model
from .artifacts import fsync_directory, preflight_artifact
from .cifar10_data import (AUTHORIZED_CLIENTS, CIFAR10Data, client_partition,
                           load_cifar10)
from .errors import FLRuntimeError


MODEL_FORMAT = _model.MODEL_FORMAT
MAX_MODEL_BYTES = _model.MAX_MODEL_BYTES
MODEL_CLASS = _model.MODEL_CLASS
BATCH_SIZE = 64
TRAIN_SAMPLES_PER_CLIENT = 10_000
TEST_SAMPLE_COUNT = 10_000
NUM_CLASSES = 10
UPDATE_FIELDS = {'model_format', 'state_dict', 'base_model_sha256', 'node_id',
                 'round_index', 'sample_count', 'optimizer_steps', 'train_loss', 'device',
                 'training_started_at_ms', 'training_finished_at_ms', 'training_duration_seconds'}
PREPARATION_FIELDS = {'model_format', 'sample_count', 'data_sha256', 'device', 'data_seed'}


def validate_config(config):
    """Accept only the deterministic local-data/partition seed."""
    if (not isinstance(config, Mapping) or set(config) != {'data_seed'}
            or type(config['data_seed']) is not int or not 0 < config['data_seed'] < 2 ** 63):
        raise FLRuntimeError('invalid_algorithm_config',
                             'CIFAR-10 algorithm_config 仅允许正整数 data_seed（小于 2**63）')
    return config['data_seed']


def _valid_sha(value) -> bool:
    return type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def validate_preparation_report(report, *, expected_samples, require_gpu=True,
                                expected_seed=None, model_module=_model):
    """Validate bounded preparation telemetry without accepting extra fields."""
    if (type(expected_samples) is not int
            or expected_samples not in (TRAIN_SAMPLES_PER_CLIENT, TEST_SAMPLE_COUNT)
            or type(require_gpu) is not bool
            or (expected_seed is not None and
                (type(expected_seed) is not int or not 0 < expected_seed < 2 ** 63))):
        raise FLRuntimeError('invalid_cifar10_preparation', '准备报告检查条件无效')
    if (not isinstance(report, Mapping) or set(report) != PREPARATION_FIELDS
            or report['model_format'] != model_module.MODEL_FORMAT
            or type(report['sample_count']) is not int
            or report['sample_count'] != expected_samples
            or type(report['data_seed']) is not int
            or not 0 < report['data_seed'] < 2 ** 63
            or (expected_seed is not None and report['data_seed'] != expected_seed)):
        raise FLRuntimeError('invalid_cifar10_preparation', '准备报告格式、样本数或 data_seed 不匹配')
    digests = report['data_sha256']
    expected_names = (
        ('test_batch',) if not require_gpu else
        ('data_batch_1', 'data_batch_2', 'data_batch_3', 'data_batch_4', 'data_batch_5')
    )
    if (not isinstance(digests, Mapping) or set(digests) != set(expected_names)
            or any(not _valid_sha(value) for value in digests.values())):
        raise FLRuntimeError('invalid_cifar10_preparation', 'CIFAR-10 原始文件摘要无效')
    device = report['device']
    if (not isinstance(device, Mapping)
            or set(device) != {'type', 'name', 'torch_version', 'cuda_version'}
            or any(type(value) is not str or not 0 < len(value) <= 128 for value in device.values())
            or device['type'] not in ('cuda', 'cpu')
            or (require_gpu and device['type'] != 'cuda')
            or (device['type'] == 'cuda' and device['cuda_version'] == 'unavailable')):
        raise FLRuntimeError('invalid_cifar10_preparation', '准备报告设备或依赖描述无效')


def _cpu_storage(storage, location):
    if location != 'cpu':
        raise FLRuntimeError('invalid_cifar10_update', 'update 必须保存 CPU 参数')
    return storage


def _load_update(path, model_module=_model):
    stream, _ = preflight_artifact(path, model_module.MAX_MODEL_BYTES)
    try:
        data = stream.read(model_module.MAX_MODEL_BYTES + 1)
    finally:
        stream.close()
    try:
        if len(data) > model_module.MAX_MODEL_BYTES:
            raise ValueError('update 超过大小限制')
        return torch.load(io.BytesIO(data), weights_only=True, map_location=_cpu_storage)
    except FLRuntimeError:
        raise
    except Exception as exc:
        raise FLRuntimeError('invalid_cifar10_update', 'update 文件格式无效') from exc


def _validate_update(value, node, round_index, base_sha, model_module=_model):
    if (type(value) is not dict or set(value) != UPDATE_FIELDS
            or value['model_format'] != model_module.MODEL_FORMAT
            or type(value['node_id']) is not int or value['node_id'] != node
            or type(value['round_index']) is not int or value['round_index'] != round_index
            or value['base_model_sha256'] != base_sha):
        raise FLRuntimeError('invalid_cifar10_update', 'update 字段、节点、轮序或基础模型摘要不匹配')
    samples, steps, loss = value['sample_count'], value['optimizer_steps'], value['train_loss']
    if (type(samples) is not int or not 0 < samples <= 50_000
            or type(steps) is not int or steps != (samples + BATCH_SIZE - 1) // BATCH_SIZE
            or type(loss) not in (int, float) or not math.isfinite(loss) or loss < 0):
        raise FLRuntimeError('invalid_cifar10_update', 'update 样本数、优化器步数或训练损失无效')
    started, finished, duration = (value['training_started_at_ms'],
                                   value['training_finished_at_ms'],
                                   value['training_duration_seconds'])
    if (type(started) is not int or started <= 0
            or type(finished) is not int or finished < started
            or type(duration) not in (int, float) or not math.isfinite(duration)
            or duration < 0):
        raise FLRuntimeError('invalid_cifar10_update', '训练起止时间或耗时 telemetry 无效')
    device = value['device']
    if (type(device) is not dict or set(device) != {'type', 'name', 'torch_version', 'cuda_version'}
            or device['type'] != 'cuda'
            or any(type(item) is not str or not 0 < len(item) <= 128 for item in device.values())):
        raise FLRuntimeError('invalid_cifar10_update', 'update 训练设备必须为有限 GPU 描述')
    model_module.validate_state_dict(value['state_dict'])


def read_update_metadata(path, *, node_id: int, round_index: int,
                         base_model_sha256: str, expected_sample_count: int,
                         model_module=_model) -> dict:
    """Read bounded update telemetry while withholding parameter tensors."""
    if (type(node_id) is not int or not 1 <= node_id <= 255
            or type(round_index) is not int or not 0 < round_index < 2 ** 63
            or not _valid_sha(base_model_sha256)
            or type(expected_sample_count) is not int
            or expected_sample_count != TRAIN_SAMPLES_PER_CLIENT):
        raise FLRuntimeError('invalid_cifar10_update', 'update 元数据预期身份、摘要或样本约束无效')
    value = _load_update(path, model_module)
    try:
        _validate_update(value, node_id, round_index, base_model_sha256, model_module)
    except (TypeError, ValueError, OverflowError, RuntimeError) as exc:
        raise FLRuntimeError('invalid_cifar10_update', 'update 元数据或参数格式无效') from exc
    if value['sample_count'] != expected_sample_count:
        raise FLRuntimeError('invalid_cifar10_update', 'update 实际样本数与预期样本数不一致')
    return {'model_format': value['model_format'],
            'base_model_sha256': value['base_model_sha256'],
            'node_id': value['node_id'], 'round_index': value['round_index'],
            'sample_count': value['sample_count'], 'optimizer_steps': value['optimizer_steps'],
            'train_loss': float(value['train_loss']), 'device': dict(value['device']),
            'training_started_at_ms': value['training_started_at_ms'],
            'training_finished_at_ms': value['training_finished_at_ms'],
            'training_duration_seconds': float(value['training_duration_seconds'])}


def _target_nodes(context) -> tuple[int, ...]:
    targets = tuple(context.target_nodes)
    if (len(targets) != AUTHORIZED_CLIENTS or any(type(node) is not int or node <= 0 for node in targets)
            or len(set(targets)) != AUTHORIZED_CLIENTS):
        raise FLRuntimeError('invalid_cifar10_participants',
                             'CIFAR-10 参考任务固定需要五个不同的客户端')
    return tuple(sorted(targets))


def aggregate_entry(current_model_path, updates_by_node, output_model_path, config, context,
                    *, model_module=_model):
    """Validate all five updates and produce a sample-weighted global model.

    Floating tensors use FP32 weighted sums.  BatchNorm ``num_batches_tracked``
    int64 buffers use the maximum count; they are counters, not trainable
    parameters, and cannot be averaged with fractional weights.
    """
    seed = validate_config(config)
    context.check_stop()
    targets = _target_nodes(context)
    if (not isinstance(updates_by_node, Mapping)
            or set(updates_by_node) != set(targets)
            or any(type(node) is not int for node in updates_by_node)):
        raise FLRuntimeError('invalid_cifar10_update', 'update 必须包含完整的五客户端集合')
    if type(context.round_index) is not int or not 1 <= context.round_index <= context.rounds:
        raise FLRuntimeError('invalid_cifar10_update', '聚合轮序无效')
    if Path(output_model_path).resolve() in {
            Path(current_model_path).resolve(),
            *(Path(path).resolve() for path in updates_by_node.values()),
    }:
        raise FLRuntimeError('invalid_cifar10_update', '输出模型不得覆盖输入制品')
    preparations = context.local_config.get('client_preparation_reports')
    if (not isinstance(preparations, Mapping) or set(preparations) != set(targets)):
        raise FLRuntimeError('invalid_cifar10_preparation', '聚合缺少完整的客户端准备报告')
    base = model_module.load_model(current_model_path)
    updates = []
    for node in targets:
        context.check_stop()
        report = preparations[node]
        accepted_samples = report.get('sample_count') if isinstance(report, Mapping) else None
        validate_preparation_report(report, expected_samples=accepted_samples,
                                    expected_seed=seed, model_module=model_module)
        value = _load_update(updates_by_node[node], model_module)
        _validate_update(value, node, context.round_index, base.sha256, model_module)
        if value['sample_count'] != accepted_samples:
            raise FLRuntimeError('invalid_cifar10_update', 'update 样本数与准备报告不一致')
        updates.append(value)
    total = sum(value['sample_count'] for value in updates)
    if total <= 0:
        raise FLRuntimeError('invalid_cifar10_update', '聚合样本数总和无效')
    state = {}
    for name, tensor in base.model.state_dict().items():
        context.check_stop()
        values = [value['state_dict'][name] for value in updates]
        if tensor.dtype == torch.int64:
            if any(value.dtype != torch.int64 or (value < 0).any().item() for value in values):
                raise FLRuntimeError('invalid_cifar10_update', 'BN计数缓冲区无效')
            state[name] = torch.stack(values).amax(dim=0).clone()
        else:
            result = torch.zeros_like(tensor)
            for value, update in zip(values, updates):
                result.add_(value, alpha=update['sample_count'] / total)
            if not torch.isfinite(result).all().item():
                raise FLRuntimeError('invalid_cifar10_update', '聚合参数出现非有限值')
            state[name] = result
    context.check_stop()
    model_module.write_model_atomic(output_model_path, state, base.initialization_seed)


def _device_report(device):
    return {'type': device.type,
            'name': torch.cuda.get_device_name(device) if device.type == 'cuda' else 'CPU',
            'torch_version': str(torch.__version__),
            'cuda_version': str(torch.version.cuda) if torch.version.cuda else 'unavailable'}


def _preparation(dataset: CIFAR10Data, device, data_seed, model_module=_model,
                 *, sample_count=None):
    actual_samples = len(dataset.labels) if sample_count is None else sample_count
    report = {'model_format': model_module.MODEL_FORMAT, 'sample_count': actual_samples,
              'data_sha256': dict(dataset.sha256), 'device': _device_report(device),
              'data_seed': data_seed}
    validate_preparation_report(report, expected_samples=actual_samples,
                                require_gpu='test_batch' not in dataset.sha256, expected_seed=data_seed,
                                model_module=model_module)
    return report


def _batches(dataset: CIFAR10Data, device, order):
    for start in range(0, len(order), BATCH_SIZE):
        indices = order[start:start + BATCH_SIZE]
        images = dataset.images[indices].to(device=device, dtype=torch.float32).div_(255.0)
        labels = dataset.labels[indices].to(device=device)
        yield images, labels


def evaluate_entry(model_path, config, context, *, model_module=_model):
    """Evaluate the global model on the complete official raw test split."""
    seed = validate_config(config)
    context.check_stop()
    artifact = model_module.load_model(model_path)
    dataset = load_cifar10(context.local_config.get('cifar10_data_dir'), 'test', context.check_stop)
    device = _cuda_device()
    model = artifact.model.to(device).eval()
    loss_sum, correct, count = 0.0, 0, 0
    with torch.inference_mode():
        for images, labels in _batches(dataset, device, torch.arange(len(dataset.labels))):
            context.check_stop()
            logits = model(images)
            loss = torch.nn.functional.cross_entropy(logits, labels, reduction='sum').item()
            if not math.isfinite(loss):
                raise FLRuntimeError('invalid_cifar10_metrics', '测试损失不是有限数值')
            loss_sum += loss
            correct += (logits.argmax(dim=1) == labels).sum().item()
            count += len(labels)
    metrics = {'loss': loss_sum / count, 'accuracy': correct / count}
    verdict, reason = None, None
    if context.round_index == context.rounds:
        baseline = context.initial_metrics
        if (not isinstance(baseline, Mapping) or set(baseline) != {'loss', 'accuracy'}
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in baseline.values())
                or baseline['loss'] < 0 or not 0 <= baseline['accuracy'] <= 1):
            raise FLRuntimeError('invalid_cifar10_metrics', '末轮评估缺少有效初始指标')
        verdict = metrics['accuracy'] > baseline['accuracy'] and metrics['loss'] < baseline['loss']
        reason = ('末轮准确率高于初始且损失低于初始' if verdict
                  else '末轮准确率和损失未同时优于初始')
    context.check_stop()
    return {'metrics': metrics,
            'preparation': _preparation(dataset, device, seed, model_module)
            if context.round_index == 0 else None,
            'verdict': verdict, 'reason': reason}


def _cuda_device():
    if not torch.cuda.is_available():
        raise FLRuntimeError('cifar10_gpu_unavailable', 'CIFAR-10 实验要求 GPU，CUDA 不可用')
    # 各组以相同的 FP32 和 cuDNN 算子设置运行。
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.deterministic = True
    return torch.device('cuda', 0)


def _prepare_gpu(model_module=_model):
    device = _cuda_device()
    try:
        with torch.random.fork_rng(devices=[]):
            probe = model_module.MODEL_CLASS().to(device)
        probe.train()
        loss = torch.nn.functional.cross_entropy(
            probe(torch.zeros(2, 3, 32, 32, dtype=torch.float32, device=device)),
            torch.zeros(2, dtype=torch.long, device=device))
        loss.backward()
        torch.optim.SGD(probe.parameters(), lr=0.01, momentum=0, weight_decay=0).step()
        torch.cuda.synchronize(device)
        if not math.isfinite(loss.item()):
            raise ValueError('GPU 准备损失无效')
    except Exception as exc:
        raise FLRuntimeError('cifar10_gpu_preparation_failed', 'GPU 前反向或优化器准备失败') from exc
    return device


def _write_update_atomic(path, value, context, model_module=_model):
    temporary, published = None, False
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f'.{path.name}.', delete=False) as stream:
            temporary = stream.name
            torch.save(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        restored = _load_update(temporary, model_module)
        _validate_update(restored, value['node_id'], value['round_index'],
                         value['base_model_sha256'], model_module)
        context.check_stop()
        os.link(temporary, path)
        published = True
        fsync_directory(path.parent)
    except OSError as exc:
        if published:
            path.unlink()
        raise FLRuntimeError('cifar10_update_write_failed', 'update 原子发布失败，输出须为新文件') from exc
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError as exc:
                raise FLRuntimeError('cifar10_update_cleanup_failed', 'update 临时文件清理失败') from exc


def client_entry(runtime, config, context, *, model_module=_model):
    """Run full local epochs on one deterministic partition and submit each update."""
    seed = validate_config(config)
    context.check_stop()
    device = _prepare_gpu(model_module)
    context.check_stop()
    targets = _target_nodes(context)
    dataset = load_cifar10(context.local_config.get('cifar10_data_dir'), 'train', context.check_stop)
    client_index = targets.index(context.node_id)
    partition = client_partition(dataset.labels, client_index, AUTHORIZED_CLIENTS, seed)
    local_dataset = CIFAR10Data(dataset.images, dataset.labels, dataset.sha256)
    if len(partition) != TRAIN_SAMPLES_PER_CLIENT:
        raise FLRuntimeError('invalid_cifar10_training', 'CIFAR-10 分区样本数必须为 10000')
    context.report_prepared(_preparation(local_dataset, device, seed, model_module,
                                         sample_count=len(partition)))
    generator = torch.Generator(device='cpu').manual_seed(seed)
    for index in range(1, context.rounds + 1):
        current = context.for_phase('training', round_index=index)
        current.check_stop()
        artifact = model_module.load_model(runtime.wait_for_model())
        current.check_stop()
        model = artifact.model.to(device).train()
        optimizer = torch.optim.SGD(model.parameters(), lr=0.01, momentum=0, weight_decay=0)
        training_started_at_ms = int(time.time() * 1000)
        training_started_monotonic = time.monotonic()
        samples, steps, loss_sum = 0, 0, 0.0
        order = partition[torch.randperm(len(partition), generator=generator)]
        for images, labels in _batches(local_dataset, device, order):
            current.check_stop()
            optimizer.zero_grad(set_to_none=True)
            loss = torch.nn.functional.cross_entropy(model(images), labels)
            if not math.isfinite(loss.item()):
                raise FLRuntimeError('invalid_cifar10_metrics', '训练损失不是有限数值')
            loss.backward()
            optimizer.step()
            samples += len(labels)
            steps += 1
            loss_sum += loss.item() * len(labels)
        if samples != TRAIN_SAMPLES_PER_CLIENT or steps != (samples + BATCH_SIZE - 1) // BATCH_SIZE:
            raise FLRuntimeError('invalid_cifar10_training', '本轮必须完整执行固定分区及尾批次')
        training_finished_at_ms = int(time.time() * 1000)
        training_duration_seconds = time.monotonic() - training_started_monotonic
        value = {'model_format': model_module.MODEL_FORMAT,
                 'state_dict': {name: tensor.detach().cpu().clone()
                                for name, tensor in model.state_dict().items()},
                 'base_model_sha256': artifact.sha256, 'node_id': current.node_id,
                 'round_index': index, 'sample_count': samples, 'optimizer_steps': steps,
                 'train_loss': loss_sum / samples, 'device': _device_report(device),
                 'training_started_at_ms': training_started_at_ms,
                 'training_finished_at_ms': training_finished_at_ms,
                 'training_duration_seconds': training_duration_seconds}
        current.check_stop()
        output = Path(current.artifact_dir) / f'update-{index:04d}.pt'
        _write_update_atomic(output, value, current, model_module)
        current.check_stop()
        runtime.submit_update(str(output))
        current.report_round_complete(index)
