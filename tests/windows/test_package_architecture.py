"""Verify Windows artifact labels against executable headers, including on Linux."""

import importlib.util
import struct
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "reach_build_binary", Path(__file__).resolve().parents[2] / "scripts/build_binary.py"
)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


@pytest.mark.parametrize(("machine", "expected"), [(0xAA64, "arm64"), (0x8664, "x86_64")])
def test_artifact_architecture_comes_from_pe_header(tmp_path, machine, expected):
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<H", data, 132, machine)
    binary = tmp_path / "amplifier-reach.exe"
    binary.write_bytes(data)
    assert build.pe_architecture(binary) == expected


def test_unknown_machine_is_not_claimed_as_arm(tmp_path):
    binary = tmp_path / "amplifier-reach.exe"
    binary.write_bytes(b"not an executable")
    with pytest.raises(ValueError, match="Not a Windows executable"):
        build.pe_architecture(binary)


def test_architecture_aliases():
    assert build.architecture("aarch64") == build.architecture("ARM64") == "arm64"
    assert build.architecture("AMD64") == "x86_64"
