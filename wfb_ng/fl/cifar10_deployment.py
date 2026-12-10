"""Published canonical CIFAR-10 algorithm bundle mapping."""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Cifar10Deployment:
    algorithm_id: str
    model_format: str
    module_name: str


CANONICAL_CIFAR10_DEPLOYMENT = Cifar10Deployment(
    algorithm_id='cifar10-resnet18-fedavg-fp32-v1',
    model_format='cifar10-resnet18-fp32-v1',
    module_name='wfb_ng.fl.cifar10_resnet18',
)
CANONICAL_CIFAR10_ENTRIES = (
    'wfb_ng.fl.cifar10_resnet18:client_entry',
    'wfb_ng.fl.cifar10_resnet18:aggregate_entry',
    'wfb_ng.fl.cifar10_resnet18:evaluate_entry',
)
_KNOWN_CIFAR10_ENTRIES = frozenset(CANONICAL_CIFAR10_ENTRIES)


def is_known_cifar10_entry(value: object) -> bool:
    return isinstance(value, str) and value in _KNOWN_CIFAR10_ENTRIES


def get_cifar10_deployment(client_entry: object, aggregate_entry: object,
                           evaluate_entry: object) -> Optional[Cifar10Deployment]:
    """Return the bundle only for the exact callable-position triple."""
    if (client_entry, aggregate_entry, evaluate_entry) != CANONICAL_CIFAR10_ENTRIES:
        return None
    return CANONICAL_CIFAR10_DEPLOYMENT
