"""CIFAR-10 FedAvg arithmetic and bounded telemetry tests."""
from pathlib import Path
from types import SimpleNamespace

import pytest
import torch
from torch import nn

from wfb_ng.fl import cifar10
from wfb_ng.fl.artifacts import file_sha256
from wfb_ng.fl.errors import FLRuntimeError


class TinyModel(nn.Module):
    def __init__(self):
        super().__init__()
        self.weight = nn.Parameter(torch.zeros(1, dtype=torch.float32))
        self.register_buffer('num_batches_tracked', torch.zeros(1, dtype=torch.int64))


class TinyModule:
    MODEL_FORMAT = 'tiny-cifar-fixture'
    MAX_MODEL_BYTES = 1024 * 1024
    MODEL_CLASS = TinyModel

    @staticmethod
    def validate_state_dict(state):
        if (set(state) != {'weight', 'num_batches_tracked'}
                or state['weight'].shape != (1,)
                or state['weight'].dtype != torch.float32
                or state['num_batches_tracked'].dtype != torch.int64):
            raise FLRuntimeError('invalid_fixture', 'bad fixture state')

    @staticmethod
    def load_model(path):
        value = torch.load(path, weights_only=True)
        model = TinyModel()
        model.load_state_dict(value['state_dict'])
        return SimpleNamespace(model=model, initialization_seed=7,
                               sha256=file_sha256(path))

    @staticmethod
    def write_model_atomic(path, state, seed):
        TinyModule.validate_state_dict(state)
        torch.save({'state_dict': state, 'seed': seed}, path)
        return file_sha256(path)


class Context:
    target_nodes = (1, 2, 3, 4, 5)
    rounds = 1
    round_index = 1
    local_config = {}

    def check_stop(self):
        return None


def _preparation(seed=2026):
    return {'model_format': TinyModule.MODEL_FORMAT, 'sample_count': 10_000,
            'data_sha256': {f'data_batch_{n}': f'{n:064x}' for n in range(1, 6)},
            'device': {'type': 'cuda', 'name': 'fixture GPU', 'torch_version': 'fixture',
                       'cuda_version': 'fixture'}, 'data_seed': seed}


def _update(path, base_sha, node, value, counter):
    payload = {'model_format': TinyModule.MODEL_FORMAT,
               'state_dict': {'weight': torch.tensor([value]),
                              'num_batches_tracked': torch.tensor([counter], dtype=torch.int64)},
               'base_model_sha256': base_sha, 'node_id': node, 'round_index': 1,
               'sample_count': 10_000, 'optimizer_steps': 157, 'train_loss': 1.0,
               'device': {'type': 'cuda', 'name': 'fixture GPU', 'torch_version': 'fixture',
                          'cuda_version': 'fixture'},
               'training_started_at_ms': 1_000 + node,
               'training_finished_at_ms': 2_000 + node,
               'training_duration_seconds': float(node)}
    torch.save(payload, path)


def test_aggregate_averages_float_and_preserves_bn_counter_policy(tmp_path):
    current = tmp_path / 'current.pt'
    torch.save({'state_dict': {'weight': torch.tensor([0.0]),
                               'num_batches_tracked': torch.tensor([1], dtype=torch.int64)}}, current)
    base_sha = file_sha256(current)
    updates = {}
    for node in Context.target_nodes:
        path = tmp_path / f'update-{node}.pt'
        _update(path, base_sha, node, float(node), node * 10)
        updates[node] = str(path)
    context = Context()
    context.local_config = {'client_preparation_reports':
                             {node: _preparation() for node in context.target_nodes}}
    output = tmp_path / 'aggregate.pt'

    cifar10.aggregate_entry(current, updates, output, {'data_seed': 2026}, context,
                            model_module=TinyModule)
    result = torch.load(output, weights_only=True)['state_dict']
    assert result['weight'].item() == pytest.approx(3.0)
    assert result['num_batches_tracked'].item() == 50


def test_read_update_metadata_exposes_bounded_training_duration(tmp_path):
    current = tmp_path / 'current.pt'
    torch.save({'state_dict': {'weight': torch.tensor([0.0]),
                               'num_batches_tracked': torch.tensor([1], dtype=torch.int64)}}, current)
    path = tmp_path / 'update.pt'
    _update(path, file_sha256(current), 2, 2.0, 20)

    metadata = cifar10.read_update_metadata(
        path, node_id=2, round_index=1, base_model_sha256=file_sha256(current),
        expected_sample_count=10_000, model_module=TinyModule)
    assert metadata['training_started_at_ms'] == 1002
    assert metadata['training_finished_at_ms'] == 2002
    assert metadata['training_duration_seconds'] == 2.0
    assert 'state_dict' not in metadata


def test_five_client_boundary_rejects_partial_target_set():
    context = Context()
    context.target_nodes = (1, 2, 3, 4)
    with pytest.raises(FLRuntimeError, match='五个'):
        cifar10._target_nodes(context)
