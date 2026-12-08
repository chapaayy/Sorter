"""Isolated tools media contracts; ordinary FO profiles are untouched."""
from pathlib import Path
import pytest
from PIL import Image
from server.media import tool_conversion as tools


def test_photo_keep_preserves_original(tmp_path):
    source, result = tmp_path / 'input.png', tmp_path / 'output.png'
    Image.new('RGBA', (10, 10), (1, 2, 3, 4)).save(source)
    original = source.read_bytes()
    assert tools.convert_photo(source, result, tools.PhotoProfile('png'),
                               max_bytes=1024**2) == 'keep'
    assert source.read_bytes() == original
    assert not result.exists()


def test_photo_cap_and_cancel_preserve_original(tmp_path):
    source, result = tmp_path / 'input.png', tmp_path / 'output.bmp'
    Image.new('RGB', (32, 32)).save(source)
    original = source.read_bytes()
    with pytest.raises(ValueError):
        tools.convert_photo(source, result, tools.PhotoProfile('bmp'), max_bytes=10)
    assert source.read_bytes() == original
    assert not result.exists()
    with pytest.raises(InterruptedError):
        tools.convert_photo(source, result, tools.PhotoProfile('bmp'),
                            max_bytes=1024**2, stop=lambda: True)
    assert not result.exists()


def test_photo_output(tmp_path):
    source, result = tmp_path / 'input.png', tmp_path / 'output.jpg'
    Image.new('RGBA', (32, 16), (0, 0, 0, 0)).save(source)
    assert tools.convert_photo(source, result, tools.PhotoProfile('jpg', size=(16, 16)),
                               max_bytes=1024**2) == 'converted'
    with Image.open(result) as image:
        assert image.size == (16, 8)
        assert image.getpixel((0, 0)) == (255, 255, 255)
    assert source.exists()


def test_profile_validation():
    with pytest.raises(ValueError):
        tools.VideoProfile('webm', codec='h264')
    with pytest.raises(ValueError):
        tools.VideoProfile('mp4', fps=True)
    with pytest.raises(ValueError):
        tools.PhotoProfile('png', quality=80)
    with pytest.raises(ValueError):
        tools.PhotoProfile('jpg', force='true')
