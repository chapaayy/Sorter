"""Standalone conversion primitives; never mutate or remove the input file.

The caller owns paths, publication, database state, CPU affinity and cleanup.
A 'keep' result means the caller may publish the original without copying it.
"""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import math
import subprocess
from functools import lru_cache

from PIL import Image, ImageCms, ImageOps

from .formats import PIXEL_LIMIT, probe, register_heif, _webm
from .video import _base, _run, thread_budget

PHOTO_TARGETS = {'jpg': 'JPEG', 'png': 'PNG', 'webp': 'WEBP', 'bmp': 'BMP', 'tiff': 'TIFF'}
VIDEO_TARGETS = {
    'mp4': (('h264', 'hevc'), ('aac', 'mp3')),
    'webm': (('vp9', 'vp8'), ('opus', 'vorbis')),
    'mov': (('h264', 'hevc'), ('aac', 'pcm_s16le')),
    'mkv': (('h264', 'hevc', 'vp9'), ('aac', 'opus', 'flac')),
    'avi': (('mpeg4',), ('mp3', 'pcm_s16le')),
}
ENCODERS = {'h264': 'libx264', 'hevc': 'libx265', 'vp9': 'libvpx-vp9',
            'vp8': 'libvpx', 'mpeg4': 'mpeg4', 'aac': 'aac', 'mp3': 'libmp3lame',
            'opus': 'libopus', 'vorbis': 'libvorbis', 'pcm_s16le': 'pcm_s16le', 'flac': 'flac'}
MUXERS = {'mp4': 'mp4', 'webm': 'webm', 'mov': 'mov', 'mkv': 'matroska', 'avi': 'avi'}


def _validate(quality, size):
    if quality is not None and (type(quality) is not int or not 1 <= quality <= 100):
        raise ValueError('Качество должно быть от 1 до 100')
    if size is not None and (not isinstance(size, (list, tuple)) or len(size) != 2 or any(type(n) is not int or n < 2 for n in size)
                             or size[0] * size[1] > PIXEL_LIMIT):
        raise ValueError('Недопустимое разрешение')


@dataclass(frozen=True)
class PhotoProfile:
    target: str = 'jpg'
    quality: int | None = None
    size: tuple[int, int] | None = None
    force: bool = False

    def __post_init__(self):
        if type(self.force) is not bool:
            raise ValueError('Недопустимый параметр принудительного перекодирования')
        if self.target not in PHOTO_TARGETS:
            raise ValueError('Недопустимый формат фотографии')
        _validate(self.quality, self.size)
        if self.quality is not None and self.target not in ('jpg', 'webp'):
            raise ValueError('Этот формат не поддерживает настройку качества')


@dataclass(frozen=True)
class VideoProfile:
    target: str = 'mp4'
    codec: str | None = None
    audio: str | None = None
    quality: int | None = None
    size: tuple[int, int] | None = None
    fps: float | None = None
    force: bool = False

    def __post_init__(self):
        if type(self.force) is not bool:
            raise ValueError('Недопустимый параметр принудительного перекодирования')
        if self.target not in VIDEO_TARGETS:
            raise ValueError('Недопустимый контейнер видео')
        video, audio = VIDEO_TARGETS[self.target]
        if self.codec is not None and self.codec not in video:
            raise ValueError('Несовместимый видеокодек')
        if self.audio is not None and self.audio not in audio:
            raise ValueError('Несовместимый аудиокодек')
        _validate(self.quality, self.size)
        if self.size and any(n % 2 for n in self.size):
            raise ValueError('Размер видео должен быть чётным')
        if self.fps is not None and (type(self.fps) not in (int, float) or not math.isfinite(self.fps) or not 1 <= self.fps <= 120):
            raise ValueError('Недопустимая частота кадров')


def _check_output(source, out):
    if out.exists() or out.is_symlink() or source.resolve() == out.resolve():
        raise FileExistsError('Путь результата уже занят')


def _stop(stop):
    if stop and stop():
        raise InterruptedError('Перекодирование остановлено')


def _rgb(image, icc, *, srgb=False):
    alpha = image.convert('RGBA').getchannel('A') if (
        image.mode in ('RGBA', 'LA', 'PA') or 'transparency' in image.info) else None
    if image.mode in ('L', 'LA'):
        color = image.getchannel('L')
    elif image.mode == 'CMYK':
        color = image
    else:
        color = image.convert('RGB')
    if icc and (srgb or color.mode != 'RGB'):
        color = ImageCms.profileToProfile(color, ImageCms.getOpenProfile(BytesIO(icc)),
                    ImageCms.createProfile('sRGB'), outputMode='RGB')
        icc = color.info.get('icc_profile')
    else:
        color = color.convert('RGB')
    if alpha is not None:
        color.putalpha(alpha)
    return color, icc


class _BoundedWriter:
    """Pillow writes through this object; no raw fd escape from the byte cap."""
    def __init__(self, stream, limit, stop):
        self.stream, self.limit, self.stop = stream, limit, stop

    def write(self, data):
        _stop(self.stop)
        if self.stream.tell() + len(data) > self.limit:
            raise ValueError('Достигнут лимит размера результата')
        return self.stream.write(data)

    def tell(self):
        return self.stream.tell()

    def seek(self, offset, whence=0):
        pos = self.stream.seek(offset, whence)
        if pos > self.limit:
            raise ValueError('Достигнут лимит размера результата')
        return pos

    def flush(self):
        return self.stream.flush()


def _output_limit(max_bytes):
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError('Недостаточно зарезервированного места для результата')
    return max_bytes


@lru_cache(maxsize=1)
def _ffmpeg_names():
    def names(flag, prefix_length):
        result = subprocess.run(['ffmpeg', '-hide_banner', flag],
            capture_output=True, text=True, check=True, timeout=15)
        available = set()
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) >= 2 and len(fields[0]) == prefix_length and fields[0][0] != '=':
                available.update(fields[1].split(','))
        return available
    # Encoder flags have six characters. Muxer flags are D/E, with
    # the leading blank stripped by split() for output-only muxers.
    encoders = names('-encoders', 6)
    result = subprocess.run(['ffmpeg', '-hide_banner', '-muxers'],
        capture_output=True, text=True, check=True, timeout=15)
    muxers = set()
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] in ('E', 'DE'):
            muxers.update(fields[1].split(','))
    return encoders, muxers


def conversion_capabilities():
    """Only profiles with encoders and muxers in this installed FFmpeg."""
    encoders, muxers = _ffmpeg_names()
    Image.init()
    photos = [key for key, name in PHOTO_TARGETS.items() if name in Image.SAVE]
    videos = {}
    for key, (video, audio) in VIDEO_TARGETS.items():
        v = [codec for codec in video if ENCODERS[codec] in encoders]
        a = [codec for codec in audio if ENCODERS[codec] in encoders]
        if MUXERS[key] in muxers and v and a:
            videos[key] = {'video': v, 'audio': a}
    return {'photos': photos, 'videos': videos}


def convert_photo(source: Path, out: Path, profile: PhotoProfile, *, max_bytes, stop=None):
    max_bytes = _output_limit(max_bytes)
    _check_output(source, out)
    _stop(stop)
    register_heif()
    target = PHOTO_TARGETS[profile.target]
    created = False
    try:
        with Image.open(source) as original:
            if original.format not in ('JPEG','MPO','PNG','WEBP','BMP','TIFF','GIF','HEIF','AVIF','ICO','JPEG2000','PPM','TGA','PCX'):
                raise ValueError('Неподдерживаемый формат изображения')
            if original.width * original.height > PIXEL_LIMIT:
                raise ValueError('Слишком большое разрешение изображения')
            image = ImageOps.exif_transpose(original)
            image.load()
            same = original.format == target or (target == 'JPEG' and original.format == 'MPO')
            if (same and not profile.force and profile.quality is None
                    and original.getexif().get(274, 1) == 1
                    and (profile.size is None or all(a <= b for a, b in zip(image.size, profile.size)))):
                return 'keep'
            if profile.size:
                image.thumbnail(profile.size, Image.Resampling.LANCZOS)
            icc = image.info.get('icc_profile')
            transparent = image.mode in ('RGBA', 'LA', 'PA') or 'transparency' in image.info
            if target == 'BMP' or target == 'WEBP' or (target == 'JPEG' and (transparent or image.mode not in ('RGB', 'L'))) or (
                    target == 'PNG' and image.mode not in ('RGB', 'RGBA', 'L', 'LA', 'P', '1', 'I', 'I;16')) or (
                    target == 'TIFF' and transparent and image.mode != 'RGBA'):
                image, icc = _rgb(image, icc, srgb=target == 'BMP')
            if target in ('JPEG', 'BMP') and image.mode == 'RGBA':
                background = Image.new('RGB', image.size, 'white')
                background.paste(image, mask=image.getchannel('A'))
                image = background
            options = {}
            if icc and target != 'BMP' and image.mode in ('RGB', 'RGBA', 'L', 'CMYK'):
                options['icc_profile'] = icc
            if target in ('JPEG', 'WEBP'):
                options['quality'] = profile.quality or 95
            if target == 'JPEG':
                options['subsampling'] = 0
            _stop(stop)
            with out.open('xb') as output:
                created = True
                image.save(_BoundedWriter(output, max_bytes, stop), format=target, **options)
        _stop(stop)
        with Image.open(out) as result:
            if result.format != target:
                raise ValueError('Неверный формат результата')
            result.verify()
        with Image.open(out) as result:
            result.load()
        return 'converted'
    except BaseException:
        if created:
            out.unlink(missing_ok=True)
        raise


def _container_matches(source, meta, target):
    names = set(meta.container.split(','))
    if target == 'mp4':
        return 'mp4' in names and meta.brand in {'isom', 'iso2', 'iso4', 'iso5', 'iso6', 'mp41', 'mp42', 'avc1', 'M4V'}
    if target == 'mov':
        return 'mov' in names and meta.brand == 'qt'
    if target in ('webm', 'mkv'):
        return 'matroska' in names and _webm(source) == (target == 'webm')
    return 'avi' in names


def convert_video(source: Path, out: Path, profile: VideoProfile, *, cpus=2, stop=None, progress=None, meta=None, max_bytes=None):
    _check_output(source, out)
    _stop(stop)
    max_bytes = _output_limit(max_bytes)
    meta = meta or probe(source)
    available = conversion_capabilities()['videos'].get(profile.target)
    if not available:
        raise ValueError('Контейнер недоступен в установленном FFmpeg')
    video, audio = available['video'], available['audio']
    codec, acodec = profile.codec or video[0], profile.audio or audio[0]
    if codec not in video or acodec not in audio:
        raise ValueError('Кодек недоступен в установленном FFmpeg')
    copy_video = (meta.codec == codec and meta.pixel_format in ('yuv420p', 'yuvj420p')
                  and not profile.force and profile.quality is None and profile.size is None and profile.fps is None)
    copy_audio = meta.audio in (None, acodec) and not profile.force
    if copy_video and copy_audio and _container_matches(source, meta, profile.target):
        return 'keep'
    decode, encode = thread_budget(cpus)
    args = [*_base(decode), '-i', str(source), '-map', '0:V:0', '-map', '0:a:0?',
            '-map_metadata', '-1', '-map_chapters', '-1']
    if copy_video:
        args += ['-c:v', 'copy']
    else:
        quality = profile.quality or 80
        args += ['-c:v', ENCODERS[codec], '-pix_fmt', 'yuv420p', '-threads:v', str(encode)]
        if codec in ('h264', 'hevc'):
            args += ['-preset', 'fast', '-crf', str(round(51 - quality * .39))]
            if codec == 'hevc':
                args += ['-x265-params', f'pools={encode}:frame-threads=1']
        elif codec in ('vp8', 'vp9'):
            args += ['-crf', str(round(63 - quality * .42)), '-b:v', '0' if codec == 'vp9' else '2M', '-deadline', 'good', '-cpu-used', '4']
        else:
            args += ['-q:v', str(max(2, round(31 - quality * .29)))]
        filters = []
        if profile.size:
            w, h = profile.size
            filters.append(f'scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2')
        filters.append('pad=ceil(iw/2)*2:ceil(ih/2)*2')
        args += ['-vf', ','.join(filters)]
        if profile.fps is not None:
            args += ['-r', str(profile.fps)]
    args += ['-c:a', 'copy' if copy_audio else ENCODERS[acodec]]
    if meta.audio and not copy_audio and acodec in ('aac', 'mp3', 'opus', 'vorbis'):
        args += ['-ac', '2', '-b:a', '160k']
    if profile.target in ('mp4', 'mov'):
        args += ['-movflags', '+faststart']
    if progress:
        args[1:1] = ['-progress', 'pipe:1', '-nostats', '-stats_period', '0.5']
    with out.open('xb'):
        pass
    try:
        _run([*args, '-f', MUXERS[profile.target], str(out)], timeout=3600, stop=stop, progress=progress, limit=max_bytes)
        _stop(stop)
        result = probe(out)
        if out.stat().st_size >= max_bytes:
            raise ValueError('Достигнут лимит размера результата')
        if meta.duration and (not result.duration or abs(result.duration-meta.duration)>max(1.0,meta.duration*.02)):
            raise ValueError('Длительность результата не соответствует оригиналу')
        if (not _container_matches(out, result, profile.target) or result.codec != codec
                or result.audio != (acodec if meta.audio else None)):
            raise ValueError('Результат не соответствует выбранному формату')
        return 'remux' if copy_video and copy_audio else 'converted'
    except BaseException:
        out.unlink(missing_ok=True)
        raise
