"""Compatibility checks for inference on Apple Silicon."""

from functools import cache
from types import MethodType


@cache
def _drops_linear_bias():
    import torch

    # Some Metal runtimes silently omit the bias for batched inputs.
    # https://github.com/pytorch/pytorch/issues/188438
    with torch.inference_mode():
        x = torch.zeros(1, 16, 64, device="mps")
        weight = torch.zeros(64, 64, device="mps")
        bias = torch.ones(64, device="mps")
        result = torch.nn.functional.linear(x, weight, bias)
        return not result.cpu().eq(1).all().item()


def _linear_with_bias(layer, x):
    from torch.nn.functional import linear

    return linear(x, layer.weight.to(x.dtype)) + layer.bias.to(x.dtype)


def fix_linear_bias(model):
    """Keep the original modules and hooks, including Whisper's key/value cache."""
    import torch

    if _drops_linear_bias():
        for layer in model.modules():
            if isinstance(layer, torch.nn.Linear) and layer.bias is not None:
                layer.forward = MethodType(_linear_with_bias, layer)
