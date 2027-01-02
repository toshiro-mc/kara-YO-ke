"""Pinned PyTorch wheels for Windows CPU/CUDA and macOS. ROCm uses the AMD index."""

from dataclasses import dataclass
from urllib.parse import quote


@dataclass(frozen=True)
class Package:
    filename: str
    size: int
    sha256: str
    repository: str

    @property
    def url(self):
        return self.repository + quote(self.filename)

    @property
    def name(self):
        return self.filename.partition("-")[0]

    @property
    def version(self):
        return self.filename.split("-")[1]


def _windows(name, variant, size, digest):
    return Package(f"{name}-2.8.0+{variant}-cp311-cp311-win_amd64.whl", size, digest,
                   f"https://download.pytorch.org/whl/{variant}/")


_PYPI = "https://files.pythonhosted.org/packages/"
PACKAGES = {
    "cu126": (
        _windows("torch", "cu126", 2915474854, "cfb2c640a8955fbd8686c056802f53a512b610c098960d6dad5800cbc16c02b6"),
        _windows("torchaudio", "cu126", 4242362, "48e19338f6fd24588cd5608b21087d00b80e30ddf054d9ce83f792a4b0025d7f"),
    ),
    "cpu": (
        _windows("torch", "cpu", 619392861, "7631ef49fbd38d382909525b83696dc12a55d68492ade4ace3883c62b9fc140f"),
        _windows("torchaudio", "cpu", 2501032, "db37df7eee906f8fe0a639fdc673f3541cb2e173169b16d4133447eb922d1938"),
    ),
    "macos-arm64": (
        Package("torch-2.8.0-cp311-none-macosx_11_0_arm64.whl", 73621174,
                "5ae0524688fb6707c57a530c2325e13bb0090b745ba7b4a2cd6a3ce262572916",
                _PYPI + "a4/5e/05a5c46085d9b97e928f3f037081d3d2b87fb4b4195030fc099aaec5effc/"),
        Package("torchaudio-2.8.0-cp311-cp311-macosx_11_0_arm64.whl", 1859094,
                "c9276857d241c6de257af765c0f51fc011af38cb725401495121b280913007cf",
                _PYPI + "dd/bf/6b01ef3defb8d0a772c863588711e9b2b011c27d6b37c1b9d15a359c8442/"),
    ),
}
