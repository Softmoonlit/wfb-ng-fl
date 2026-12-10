"""Strict reader and deterministic five-client partitioner for raw CIFAR-10.

The loader consumes the official Python archive files after extraction:
``data_batch_1`` through ``data_batch_5`` and ``test_batch``.  It never
 downloads, rewrites, or normalizes the source files; conversion to FP32 is
owned by the algorithm's batch path.
"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import pickle

import numpy as np
import torch

from .artifacts import CHUNK_SIZE, preflight_artifact
from .errors import FLRuntimeError


TRAIN_BATCH_NAMES = tuple(f"data_batch_{index}" for index in range(1, 6))
TEST_BATCH_NAME = "test_batch"
SAMPLES_PER_BATCH = 10_000
IMAGE_BYTES = 3 * 32 * 32
MAX_RAW_BATCH_BYTES = 32 * 1024 * 1024
NUM_CLASSES = 10
AUTHORIZED_CLIENTS = 5
# 从 SHA-256 为 6d958be074577803d12ecdefd02955f39262c83c16fe9348329d7fe0b5c001ce 的官方归档提取。
OFFICIAL_BATCH_SHA256 = {
    'data_batch_1': '54636561a3ce25bd3e19253c6b0d8538147b0ae398331ac4a2d86c6d987368cd',
    'data_batch_2': '766b2cef9fbc745cf056b3152224f7cf77163b330ea9a15f9392beb8b89bc5a8',
    'data_batch_3': '0f00d98ebfb30b3ec0ad19f9756dc2630b89003e10525f5e148445e82aa6a1f9',
    'data_batch_4': '3f7bb240661948b8f4d53e36ec720d8306f5668bd0071dcb4e6c947f78e9682b',
    'data_batch_5': 'd91802434d8376bbaeeadf58a737e3a1b12ac839077e931237e0dcd43adcb154',
    'test_batch': 'f53d8d457504f7cff4ea9e021afcf0e0ad8e24a91f3fc42091b8adef61157831',
}


@dataclass(frozen=True)
class CIFAR10Data:
    """Loaded uint8 images, int64 labels, and source-file digests."""

    images: torch.Tensor
    labels: torch.Tensor
    sha256: dict[str, str]


def _read_source(path: Path, check_stop, expected_digest: str) -> tuple[bytes, str]:
    check_stop()
    try:
        source, before = preflight_artifact(path, MAX_RAW_BATCH_BYTES)
    except (OSError, FLRuntimeError) as exc:
        raise FLRuntimeError('invalid_cifar10_data', f'CIFAR-10 文件不可读: {path.name}') from exc
    try:
        data = bytearray()
        while len(data) <= MAX_RAW_BATCH_BYTES:
            check_stop()
            chunk = source.read(min(CHUNK_SIZE, MAX_RAW_BATCH_BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        after = os.fstat(source.fileno())
        identity = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        if any(getattr(before, key) != getattr(after, key) for key in identity):
            raise FLRuntimeError('invalid_cifar10_data', f'CIFAR-10 文件读取期间发生变化: {path.name}')
    except OSError as exc:
        raise FLRuntimeError('invalid_cifar10_data', f'CIFAR-10 文件读取失败: {path.name}') from exc
    finally:
        source.close()
    if len(data) > MAX_RAW_BATCH_BYTES:
        raise FLRuntimeError('invalid_cifar10_data', f'CIFAR-10 文件过大: {path.name}')
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_digest:
        raise FLRuntimeError('invalid_cifar10_data',
                             f'CIFAR-10 官方文件摘要不匹配: {path.name}')
    check_stop()
    return bytes(data), digest


def _unpack_batch(path: Path, check_stop, expected_digest: str) -> tuple[torch.Tensor, torch.Tensor, str]:
    raw, digest = _read_source(path, check_stop, expected_digest)
    try:
        value = pickle.loads(raw, encoding='bytes')
    except Exception as exc:
        raise FLRuntimeError('invalid_cifar10_data', f'CIFAR-10 pickle 无效: {path.name}') from exc
    if not isinstance(value, dict) or b'data' not in value or b'labels' not in value:
        raise FLRuntimeError('invalid_cifar10_data', f'CIFAR-10 pickle 字段缺失: {path.name}')
    try:
        matrix = np.asarray(value[b'data'])
        labels = np.asarray(value[b'labels'])
    except Exception as exc:
        raise FLRuntimeError('invalid_cifar10_data', f'CIFAR-10 数组字段无效: {path.name}') from exc
    if (matrix.shape != (SAMPLES_PER_BATCH, IMAGE_BYTES)
            or matrix.dtype != np.uint8 or not matrix.flags.c_contiguous
            or labels.shape != (SAMPLES_PER_BATCH,)
            or not np.issubdtype(labels.dtype, np.integer)):
        raise FLRuntimeError('invalid_cifar10_data', f'CIFAR-10 样本形状或类型错误: {path.name}')
    label_tensor = torch.from_numpy(labels.astype(np.int64, copy=True))
    if (label_tensor.min().item() < 0 or label_tensor.max().item() >= NUM_CLASSES):
        raise FLRuntimeError('invalid_cifar10_data', f'CIFAR-10 标签必须为 0..9: {path.name}')
    # Official files store RGB planes consecutively: R[1024], G[1024], B[1024].
    image_tensor = torch.from_numpy(matrix.copy()).reshape(SAMPLES_PER_BATCH, 3, 32, 32)
    check_stop()
    return image_tensor, label_tensor, digest


def load_cifar10(data_dir, split: str, check_stop) -> CIFAR10Data:
    """先校验官方批文件的 SHA-256，再解码。"""
    if split not in ('train', 'test'):
        raise FLRuntimeError('invalid_cifar10_data', 'CIFAR-10 仅支持固定 train/test raw split')
    if not isinstance(data_dir, (str, Path)) or not str(data_dir):
        raise FLRuntimeError('invalid_cifar10_data', '必须配置本机 cifar10_data_dir')
    root = Path(data_dir)
    names = TRAIN_BATCH_NAMES if split == 'train' else (TEST_BATCH_NAME,)
    images, labels, digests = [], [], {}
    for name in names:
        image_batch, label_batch, digest = _unpack_batch(
            root / name, check_stop, OFFICIAL_BATCH_SHA256[name])
        images.append(image_batch)
        labels.append(label_batch)
        digests[name] = digest
    check_stop()
    return CIFAR10Data(torch.cat(images, dim=0), torch.cat(labels, dim=0), digests)


def stratified_iid_partition(labels: torch.Tensor, num_clients: int = AUTHORIZED_CLIENTS,
                              seed: int = 0) -> tuple[torch.Tensor, ...]:
    """Return a deterministic, class-balanced IID partition of label indices.

    Each class is shuffled with a private CPU generator and divided evenly among
    clients.  A final per-client shuffle removes class-block ordering while
    preserving exact class counts.  CIFAR-10's 50,000 training samples divide
    evenly into five clients (10,000 samples and 1,000 per class each).
    """
    if (not isinstance(labels, torch.Tensor) or labels.ndim != 1
            or labels.dtype not in (torch.int64, torch.int32, torch.uint8)):
        raise ValueError('labels must be a one-dimensional integer tensor')
    if type(num_clients) is not int or not 1 <= num_clients <= labels.numel():
        raise ValueError('num_clients must be a positive integer no larger than labels')
    if type(seed) is not int or not 0 <= seed < 2 ** 63:
        raise ValueError('seed must be an integer in 0..2**63-1')
    if labels.numel() == 0 or labels.min().item() < 0 or labels.max().item() >= NUM_CLASSES:
        raise ValueError('labels must contain only CIFAR-10 classes 0..9')
    generator = torch.Generator(device='cpu').manual_seed(seed)
    result: list[list[torch.Tensor]] = [[] for _ in range(num_clients)]
    labels_cpu = labels.detach().to(device='cpu', dtype=torch.int64)
    for class_id in range(NUM_CLASSES):
        class_indices = torch.nonzero(labels_cpu == class_id, as_tuple=False).flatten()
        if class_indices.numel() % num_clients:
            raise ValueError('each class count must divide evenly among clients')
        shuffled = class_indices[torch.randperm(class_indices.numel(), generator=generator)]
        for client_index in range(num_clients):
            result[client_index].append(
                shuffled[client_index * (class_indices.numel() // num_clients):
                         (client_index + 1) * (class_indices.numel() // num_clients)])
    partitions = []
    for chunks in result:
        combined = torch.cat(chunks)
        order = torch.randperm(combined.numel(), generator=generator)
        partitions.append(combined[order])
    return tuple(partitions)


def client_partition(labels: torch.Tensor, client_index: int, num_clients: int = AUTHORIZED_CLIENTS,
                     seed: int = 0) -> torch.Tensor:
    """Select one deterministic partition by zero-based sorted-client index."""
    if type(client_index) is not int or not 0 <= client_index < num_clients:
        raise ValueError('client_index is outside the authorized client set')
    return stratified_iid_partition(labels, num_clients=num_clients, seed=seed)[client_index]
