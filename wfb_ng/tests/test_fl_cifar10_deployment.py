"""CIFAR-10 entry bundle identity tests."""

from wfb_ng.fl.cifar10_deployment import get_cifar10_deployment


def test_cifar10_resnet18_bundle_is_explicit_and_complete():
    deployment = get_cifar10_deployment(
        'wfb_ng.fl.cifar10_resnet18:client_entry',
        'wfb_ng.fl.cifar10_resnet18:aggregate_entry',
        'wfb_ng.fl.cifar10_resnet18:evaluate_entry',
    )
    assert deployment is not None
    assert deployment.algorithm_id == 'cifar10-resnet18-fedavg-fp32-v1'
    assert deployment.model_format == 'cifar10-resnet18-fp32-v1'
    assert deployment.module_name == 'wfb_ng.fl.cifar10_resnet18'


def test_cifar10_bundle_rejects_mixed_entries():
    assert get_cifar10_deployment(
        'wfb_ng.fl.cifar10_resnet18:client_entry',
        'wfb_ng.fl.cifar10:aggregate_entry',
        'wfb_ng.fl.cifar10_resnet18:evaluate_entry',
    ) is None
