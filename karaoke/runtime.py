"""Pinned native packages. The shared Python dependencies live in requirements.txt."""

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
        return self.filename.removesuffix(".tar.gz").split("-")[1]


def _windows(name, variant, size, digest):
    return Package(f"{name}-2.8.0+{variant}-cp311-cp311-win_amd64.whl", size, digest,
                   f"https://download.pytorch.org/whl/{variant}/")


_PYPI = "https://files.pythonhosted.org/packages/"
_AMD = "https://repo.radeon.com/rocm/windows/rocm-rel-7.2.1/"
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
    "rocm": (
        Package("rocm_sdk_core-7.2.1-py3-none-win_amd64.whl", 644793492,
                "f68989d48df71cbfc3cb68bf705dc37c0f56e9666feddb59a1a0f5ff7539fe1c", _AMD),
        Package("rocm_sdk_devel-7.2.1-py3-none-win_amd64.whl", 232840013,
                "19e6ee67e13432b7c1e8a4077df795dcb1239546ae314700c4b4d97e5b4b8f63", _AMD),
        Package("rocm_sdk_libraries_custom-7.2.1-py3-none-win_amd64.whl", 489964648,
                "c7fe0b0731af8896093ff69e11496830d3cb6a4aed73e895c60b7cbdc200be92", _AMD),
        Package("rocm-7.2.1.tar.gz", 15940,
                "9084902eaa69213a00a90784ad89e6e5fe73c702df0cc6cc3a70d777c7a6142b", _AMD),
        Package("torch-2.9.1+rocm7.2.1-cp312-cp312-win_amd64.whl", 821065907,
                "e88bf270163b48f7f27f7ea3db5ffb3be4ba107301933022bcb3c6ddedfeeabb", _AMD),
        Package("torchaudio-2.9.1+rocm7.2.1-cp312-cp312-win_amd64.whl", 514708,
                "62835605995c7812a3224733abf08e222afddb7a487c493521e613ca46e578ab", _AMD),
    ),
}
