"""Translate internal MegaLoc paths into portable, human-readable ZIP names."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
import hashlib
from datetime import date
import unicodedata

from . import archives
from ..storage.paths import owned_directory,owned_file,result_media_dir
from .construction_catalog import construction_title

_FORBIDDEN=re.compile(r'[<>:"/\\|?*]')
_DEVICES=re.compile(r'^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])$',re.I)
_MAX_UNITS=240
_MAX_BYTES=250


def _truncate(value,units,bytes_limit):
    value=value.encode("utf-16-le")[:2*units].decode("utf-16-le","ignore")
    return value.encode("utf-8")[:bytes_limit].decode("utf-8","ignore")


def portable_name(value,fallback,*,file=False):
    name=_FORBIDDEN.sub("_","".join(
        "_" if unicodedata.category(c) in ("Cc","Cs") else c for c in value))
    name=name.strip().rstrip(". ") or fallback
    return _with_suffix(name,"",file=file)


def _with_suffix(name,suffix,*,file):
    original_extension=Path(name).suffix if file else ""
    # Keep the actual image extension; limit it for unusual legacy names.
    extension=_truncate(original_extension,24,80)
    stem=name[:-len(original_extension)] if original_extension else name
    tail=suffix+extension
    result=(_truncate(stem,_MAX_UNITS-len(tail.encode("utf-16-le"))//2,
                      _MAX_BYTES-len(tail.encode("utf-8"))).rstrip(". ") or "_")+tail
    return "_"+result if _DEVICES.fullmatch(result.split(".",1)[0].rstrip(" ")) else result


def _key(value):
    return unicodedata.normalize("NFC",value).casefold()


def _unique(names,*,file=False):
    # Keep genuine names such as IMG (2).JPG even if IMG.JPG repeats.
    reserved={_key(name) for name in names}
    used=set()
    counters=defaultdict(lambda:2)
    for name in names:
        key=_key(name)
        candidate=name
        if key in used:
            while True:
                number=counters[key]
                counters[key]+=1
                candidate=_with_suffix(name,f" ({number})",file=file)
                if _key(candidate) not in reserved and _key(candidate) not in used:
                    break
        used.add(_key(candidate))
        yield candidate


@dataclass(frozen=True)
class ArchivePlan:
    title:str
    files:list[tuple[Path,str]]


# Dates are folder metadata, never filesystem paths. Prefer the nearest dated
# ancestor; different dated folder paths represent different source reports.
_DATE = re.compile(r"(?<!\d)(?:(\d{4})[-._](\d{1,2})[-._](\d{1,2})|(\d{1,2})[-._](\d{1,2})[-._](\d{4}))(?!\d)")


def report_identity(relative, fallback, batch_id):
    parts = (relative or "").split("/")[:-1]
    batch = str(batch_id)
    for index in range(len(parts)-1, -1, -1):
        for match in _DATE.finditer(parts[index]):
            y,m,d,day,month,year = match.groups()
            try:
                parsed = date(int(y or year), int(m or month), int(d or day))
            except ValueError:
                continue
            folder = "/".join(parts[:index+1])
            code = (batch.replace("-", "")[:8] if index == 0 else
                    hashlib.sha256((batch+"\0"+folder).encode("utf-8")).hexdigest()[:8])
            return parsed.isoformat(), code.upper()
    return fallback.isoformat(), batch.replace("-", "")[:8].upper()


def build(db,run_id,batch_id,title,rows,sam=None):
    report=db.execute("""SELECT CASE WHEN b.report_date_mode='manual' THEN b.report_date
        ELSE (COALESCE(j.started_at,j.created_at) AT TIME ZONE 'Europe/Samara')::date
        END AS archive_date FROM jobs j JOIN batches b ON b.id=j.batch_id
        WHERE j.id=%s AND b.id=%s""",(run_id,batch_id)).fetchone()
    if not report or report['archive_date'] is None:
        raise ValueError('Дата фотоотчёта не найдена')
    fallback=report['archive_date']
    # Use the full run for consistent names in full and per-construction ZIPs.
    labels=sorted({row["assigned_sam"] for row in rows})
    constructions=db.execute("""SELECT sam,kind,address FROM reference_constructions
        WHERE sam=ANY(%s)""",(labels,)).fetchall()
    names={r["sam"]:construction_title(r["sam"],r["kind"],r["address"]) for r in constructions}
    normal=[label for label in labels if label!="_Неопределено"]
    directories={}
    safe_names=list(_unique(["ВИДЕО","_Неопределено"]+
        [portable_name(names.get(label,label),"Конструкция") for label in normal]))
    directories.update(zip(normal,safe_names[2:]))
    directories["_Неопределено"]="_Неопределено"
    uploads=db.execute("""SELECT u.id,u.target_path,u.media_output_path,u.filename,m.relative_path
        FROM uploads u LEFT JOIN batch_upload_manifest_files m
        ON m.batch_id=u.batch_id AND m.upload_id=u.id
        WHERE u.batch_id=%s AND u.kind='fo' AND u.finalized
        ORDER BY u.created_at,u.id""",(batch_id,)).fetchall()
    by_id={str(u["id"]):u for u in uploads}
    by_path={}
    for upload in uploads:
        for path in (upload["target_path"],upload["media_output_path"]):
            if path:
                by_path.setdefault(str(path),upload)
    outputs=result_media_dir(run_id,db=db)
    groups=defaultdict(list)
    video_counts=defaultdict(int)
    for row in rows:
        label=row["assigned_sam"]
        query=row.get("query")
        upload=by_id.get(str(row.get("upload_id"))) or by_path.get(str(query)) or {}
        folder_date,code=report_identity(upload.get("relative_path"),fallback,batch_id)
        side=portable_name(str(row.get("side") or "Без стороны"),"Без стороны")
        if label=="_Неопределено":
            side="Без стороны"
        if row.get("media_kind")=="video":
            directory="ВИДЕО"
            key=(label,side,folder_date,code)
            video_counts[key]+=1
            suffix=Path(row.get("export_name") or upload.get("filename") or str(query or row["copy"])).suffix
            # Keep the identifiers and ordinal even for unusually long custom names.
            construction=_truncate(portable_name(label,"Неопределено"),100,100)
            side=_truncate(side,24,32)
            name=f"{construction}_{side}_{folder_date}_{code}_{video_counts[key]:03d}{suffix}"
        else:
            directory=archives.archive_member(directories[label],folder_date+" — "+code)
            original=row.get("export_name") or upload.get("filename") or Path(query or row["copy"]).name
            name=side+"_"+original
        groups[directory].append((row,portable_name(name,"Файл",file=True)))
    files=[]
    for directory,media in groups.items():
        for (row,_),name in zip(media,_unique([name for _,name in media],file=True)):
            if sam is not None and row["assigned_sam"]!=sam:
                continue
            source=owned_file(Path(row["copy"]),outputs)
            if not source.is_file():
                raise FileNotFoundError("Отсутствует готовый файл: "+source.name)
            files.append((source,directory+"/"+name))
    return ArchivePlan(portable_name(title,"Фотоотчёт"),files)
