"""Tool output profiles are independent of normal FO preparation."""
import shutil
import subprocess

import pytest
from PIL import Image

from server.media.formats import PHOTO_FORMATS, VIDEO_CODECS, probe
from server.media.tool_conversion import PhotoProfile, VideoProfile, convert_photo, convert_video


@pytest.mark.parametrize('target,expected', [('jpg', 'JPEG'), ('png', 'PNG'), ('webp', 'WEBP'), ('bmp', 'BMP'), ('tiff', 'TIFF')])
def test_photo_formats(tmp_path, target, expected):
    source = tmp_path / 'source.png'
    Image.new('RGBA', (32, 24), (255, 0, 0, 0)).save(source)
    original = source.read_bytes()
    out = tmp_path / ('output.' + target)
    assert convert_photo(source, out, PhotoProfile(target, force=True)) == 'converted'
    with Image.open(out) as image:
        assert image.format == expected
        assert image.size == (32, 24)
        if target in ('jpg', 'bmp'):
            assert all(value >= 245 for value in image.getpixel((0, 0)))
        else:
            assert image.convert('RGBA').getpixel((0, 0))[3] == 0
    assert source.read_bytes() == original


def test_photo_keep_rotation_and_collision(tmp_path):
    source, out = tmp_path / 'source.jpg', tmp_path / 'out.jpg'
    Image.new('RGB', (32, 24)).save(source)
    assert convert_photo(source, out, PhotoProfile()) == 'keep'
    assert not out.exists()
    exif = Image.Exif()
    exif[274] = 6
    Image.new('RGB', (32, 24)).save(source, exif=exif)
    assert convert_photo(source, out, PhotoProfile()) == 'converted'
    with Image.open(out) as image:
        assert image.size == (24, 32)
    saved = out.read_bytes()
    with pytest.raises(FileExistsError):
        convert_photo(source, out, PhotoProfile())
    assert out.read_bytes() == saved


def test_profiles_do_not_change_fo_formats():
    assert PHOTO_FORMATS == {'jpg': 'JPEG', 'png': 'PNG'}
    assert VIDEO_CODECS == {'mp4': ('h264', 'aac'), 'webm': ('vp9', 'opus')}
    with pytest.raises(ValueError):
        VideoProfile('webm', codec='h264')
    with pytest.raises(ValueError):
        PhotoProfile('png', quality=50)


@pytest.fixture
def video_source(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('Requires FFmpeg')
    source = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=32x24:r=5',
                    '-frames:v', '5', '-threads', '1', '-c:v', 'libx264', str(source)], check=True)
    return source


@pytest.mark.parametrize('target,action,codec', [('mp4', 'keep', 'h264'), ('mov', 'remux', 'h264'),
    ('mkv', 'remux', 'h264'), ('webm', 'converted', 'vp9'), ('avi', 'converted', 'mpeg4')])
def test_video_formats_without_audio(video_source, tmp_path, target, action, codec):
    original = video_source.read_bytes()
    out = tmp_path / ('out.' + target)
    assert convert_video(video_source, out, VideoProfile(target), cpus=2) == action
    if action == 'keep':
        assert not out.exists()
    else:
        meta = probe(out)
        assert meta.codec == codec
        assert meta.audio is None
    assert video_source.read_bytes() == original


def test_cancel_video_keeps_input(video_source, tmp_path):
    original = video_source.read_bytes()
    out = tmp_path / 'out.webm'
    calls = 0

    def stop():
        nonlocal calls
        calls += 1
        return calls > 1

    with pytest.raises(InterruptedError):
        convert_video(video_source, out, VideoProfile('webm'), stop=stop)
    assert video_source.read_bytes() == original
    assert not out.exists()


def test_photo_resize_and_icc(tmp_path):
    from PIL import ImageCms
    source, out = tmp_path / 'source.png', tmp_path / 'output.webp'
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
    Image.new('RGB', (64, 48), 'red').save(source, icc_profile=icc)
    assert convert_photo(source, out, PhotoProfile('webp', quality=80, size=(32, 32))) == 'converted'
    with Image.open(out) as image:
        assert image.size == (32, 24)
        assert image.info['icc_profile'] == icc


def test_video_audio_and_resize(video_source, tmp_path):
    source, out = tmp_path / 'audio.mp4', tmp_path / 'output.webm'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(video_source), '-f', 'lavfi',
        '-i', 'sine=frequency=440:sample_rate=48000', '-shortest', '-c:v', 'copy', '-c:a', 'aac', str(source)], check=True)
    assert convert_video(source, out, VideoProfile('webm', audio='opus', size=(16, 16), fps=10, quality=80)) == 'converted'
    meta = probe(out)
    assert meta.codec == 'vp9' and meta.audio == 'opus'
    assert meta.pixels == 16 * 12 and meta.fps == 10
