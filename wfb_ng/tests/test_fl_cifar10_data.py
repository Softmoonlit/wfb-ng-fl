"""CIFAR-10 raw format and deterministic partition tests."""
import hashlib
import pickle

import numpy as np
import pytest
import torch

from wfb_ng.fl.cifar10_data import OFFICIAL_BATCH_SHA256, load_cifar10, stratified_iid_partition
from wfb_ng.fl.errors import FLRuntimeError


def test_stratified_iid_partition_is_reproducible_and_balanced():
    labels = torch.arange(10).repeat_interleave(50)
    first = stratified_iid_partition(labels, num_clients=5, seed=2026)
    second = stratified_iid_partition(labels, num_clients=5, seed=2026)
    different = stratified_iid_partition(labels, num_clients=5, seed=2027)

    assert all(torch.equal(left, right) for left, right in zip(first, second))
    assert any(not torch.equal(left, right) for left, right in zip(first, different))
    for indices in first:
        assert len(indices) == 100
        counts = torch.bincount(labels[indices], minlength=10)
        assert counts.tolist() == [10] * 10
    assert torch.equal(torch.sort(torch.cat(first)).values, torch.arange(labels.numel()))


def _write_raw_batch(path, labels=None):
    labels = np.arange(10_000, dtype=np.int64) % 10 if labels is None else labels
    value = {b'data': np.zeros((10_000, 3_072), dtype=np.uint8),
             b'labels': labels.tolist(), b'batch_label': 'testing', b'filenames': []}
    path.write_bytes(pickle.dumps(value, protocol=4))
    return path.read_bytes()


def test_loader_reads_official_raw_test_batch_and_reports_digest(tmp_path, monkeypatch):
    raw = _write_raw_batch(tmp_path / 'test_batch')
    monkeypatch.setitem(OFFICIAL_BATCH_SHA256, 'test_batch', hashlib.sha256(raw).hexdigest())
    loaded = load_cifar10(tmp_path, 'test', lambda: None)
    assert loaded.images.shape == (10_000, 3, 32, 32)
    assert loaded.images.dtype == torch.uint8
    assert loaded.labels.dtype == torch.int64
    assert loaded.sha256 == {'test_batch': hashlib.sha256(raw).hexdigest()}


def test_loader_rejects_bad_raw_label(tmp_path, monkeypatch):
    labels = np.zeros(10_000, dtype=np.int64)
    labels[0] = 10
    raw = _write_raw_batch(tmp_path / 'test_batch', labels)
    monkeypatch.setitem(OFFICIAL_BATCH_SHA256, 'test_batch', hashlib.sha256(raw).hexdigest())
    with pytest.raises(FLRuntimeError, match='标签'):
        load_cifar10(tmp_path, 'test', lambda: None)


def test_digest_is_checked_before_pickle_deserialization(tmp_path):
    path = tmp_path / 'test_batch'
    path.write_bytes(b'not a pickle')
    with pytest.raises(FLRuntimeError, match='摘要不匹配'):
        load_cifar10(tmp_path, 'test', lambda: None)
