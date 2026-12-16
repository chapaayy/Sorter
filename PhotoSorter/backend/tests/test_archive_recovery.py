"""Missing completed ZIP can be recovered without running MegaLoc again."""
from __future__ import annotations
import json
import zipfile
from fastapi import HTTPException
import pytest
from psycopg.types.json import Jsonb

from server.database import connect
from server.services import archives,archive_pipeline,cleanup
from server.storage import paths
from .test_stage1_lifecycle import sandbox,db,_batch,_job


def test_zip_absence_is_normal_and_never_changes_job_status(sandbox):
    batch=_batch(sandbox)
    run=_job(sandbox,batch)
    try:
        with connect() as db:
            db.execute("UPDATE jobs SET snapshot=%s WHERE id=%s",(
                Jsonb({"id":run,"status":"completed","archive_state":"ready",
                       "models":{"megaloc":{"status":"completed"}}}),run))
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from server.jobs import router
        app=FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            assert client.post("/api/runs/"+run+"/archive/retry").status_code==404
        with connect() as db:
            assert db.execute("SELECT status FROM jobs WHERE id=%s",(run,)).fetchone()["status"]=="completed"
            assert db.execute("SELECT to_regclass('archive_retries') AS t").fetchone()["t"] is None
        assert not list(archives.archive_folder(run).glob("*.zip"))
    finally:
        cleanup.request(batch)
        cleanup.cleanup_one(batch)

def test_download_preserves_names_without_rerunning_megaloc(sandbox):
    from io import BytesIO
    from urllib.parse import unquote
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from server.api.routes.downloads import router
    from server.services import batches

    batch=_batch(sandbox)
    title=batches.rename(batch,"Самара 15.11")["display_name"]
    run=_job(sandbox,batch)
    model=paths.result_media_dir(run)
    sam="SAM 9961"
    address="Гагарина 64"
    with connect() as db:
        db.execute("""INSERT INTO reference_constructions(sam,city_code,construction_number,address)
            VALUES (%s,'SAM','9961',%s)""",(sam,address))
        original=db.execute("SELECT target_path FROM uploads WHERE batch_id=%s",(batch,)).fetchone()["target_path"]
        archive_day=db.execute("""SELECT (COALESCE(started_at,created_at) AT TIME ZONE 'Europe/Samara')::date AS day
            FROM jobs WHERE id=%s""",(run,)).fetchone()['day'].isoformat()
        db.execute("UPDATE uploads SET filename='IMG_0115.JPG' WHERE batch_id=%s",(batch,))
        db.execute("UPDATE jobs SET snapshot=%s WHERE id=%s",(
            Jsonb({"id":run,"status":"completed","archive_state":"ready",
                   "models":{"megaloc":{"status":"completed"}}}),run))
    rows=[]
    try:
        for folder,name,query in [(sam,"hash1.jpg",original),(sam,"hash2.jpg",original),
                                  ("_Неопределено","hash3.jpg",str(paths.batch_dir(batch)/"IMG_0914.JPG"))]:
            source=model/folder/name
            source.parent.mkdir(parents=True,exist_ok=True)
            source.write_bytes(name.encode())
            rows.append({"copy":str(source),"query":query,"assigned_sam":folder})
        from app.results.exporter import export
        manifest=export(paths.result_metadata_dir(run),rows,run_id=run)
        from types import SimpleNamespace
        info={"id":run,"batch_id":str(batch),"status":"completed",
              "models":{"megaloc":{"status":"completed"}}}
        noop=lambda *args:None
        job=SimpleNamespace(info=info,progress=noop,log=noop,stopped=lambda:False,save=noop)
        archive_pipeline.mark_on_demand(job)
        assert info["archive_state"]=="on_demand"
        assert not list(model.parent.rglob("*.zip"))
        with connect() as db:
            db.execute("UPDATE jobs SET snapshot=%s WHERE id=%s",(Jsonb(info),run))

        app=FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            reply=client.get("/api/download/"+run)
            assert reply.status_code==200, reply.text[:100]
            assert title+".zip" in unquote(reply.headers["content-disposition"])
            with zipfile.ZipFile(BytesIO(reply.content)) as result:
                expected={
                    f"{sam} — {address}/{archive_day} — {str(batch)[:8].upper()}/Без стороны_IMG_0115.JPG":b"hash1.jpg",
                    f"{sam} — {address}/{archive_day} — {str(batch)[:8].upper()}/Без стороны_IMG_0115 (2).JPG":b"hash2.jpg",
                    f"_Неопределено/{archive_day} — {str(batch)[:8].upper()}/Без стороны_IMG_0914.JPG":b"hash3.jpg",
                }
                assert {name:result.read(name) for name in result.namelist()}==expected
            group=client.get("/api/download/"+run,params={"sam":sam})
            with zipfile.ZipFile(BytesIO(group.content)) as result:
                assert result.namelist()==list(expected)[:2]
            with connect() as db:
                row=db.execute("SELECT status,snapshot FROM jobs WHERE id=%s",(run,)).fetchone()
                assert row["status"]=="completed"
                assert "archive_file" not in row["snapshot"]
            assert row["snapshot"]["archive_state"]=="on_demand"
            partial=client.get("/api/download/"+run,headers={"Range":"bytes=5-20"})
            assert partial.status_code==206
            assert partial.content==reply.content[5:21]
            from server.services import archive_cache
            import os,time
            for file in (archives.archive_folder(run)).glob("*.zip"):
                os.utime(file,(time.time()-3700,)*2)
            assert archive_cache.sweep_folder(archives.archive_folder(run))>=2
            assert not list((archives.archive_folder(run)).glob("*.zip"))
            rebuilt=client.get("/api/download/"+run)
            assert rebuilt.status_code==200
            assert rebuilt.content==reply.content
            assert manifest.is_file()
    finally:
        with connect() as db:
            db.execute("DELETE FROM reference_constructions WHERE sam=%s",(sam,))
        cleanup.request(batch)
        cleanup.cleanup_one(batch)


def test_zip_failed_integrity_check_is_never_published(tmp_path,monkeypatch):
    from .test_archives import mock_run_storage
    mock_run_storage(tmp_path,monkeypatch)
    run="20261107T120000-abcdef123456"
    source=paths.result_media_dir(run)/"SAM 0001"/"one.jpg"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"photo")
    monkeypatch.setattr(zipfile.ZipFile,"testzip",lambda _self:"SAM 0001/one.jpg")
    with pytest.raises(OSError,match="проверки ZIP"):
        archives.prepare(run,None,[(source,"SAM 0001/one.jpg")])
    archive_dir=archives.archive_folder(run)
    assert not list(archive_dir.glob("*.zip"))
    assert not list(archive_dir.glob("*.tmp"))


def test_manual_date_and_video_zip_layout(sandbox):
    from datetime import date
    batch=_batch(sandbox)
    run=_job(sandbox,batch)
    model=paths.result_media_dir(run)
    items=[]
    try:
        with connect() as db:
            db.execute("UPDATE batches SET report_date_mode='manual',report_date=%s WHERE id=%s",
                (date(2026,11,20),batch))
        for sam,kind,name,side in [
            ("SAM 0001","image","IMG_1.jpg","А"),
            ("SAM 0001","video","CLIP_1.mp4","Б"),
            ("_Неопределено","video","UNKNOWN.mp4",None),
        ]:
            source=model/sam/name
            source.parent.mkdir(parents=True,exist_ok=True)
            source.write_bytes(name.encode())
            items.append({"query":str(paths.batch_dir(batch)/name),"copy":str(source),"assigned_sam":sam,
                          "media_kind":kind,"export_name":name,"side":side})
        from app.results.exporter import export
        manifest=export(paths.result_metadata_dir(run),items,run_id=run)
        plan=archive_pipeline.named_plan(run,batch,"Отчёт по выезду")
        members={name for _,name in plan.files}
        assert members=={
            f"SAM 0001/2026-11-20 — {str(batch)[:8].upper()}/А_IMG_1.jpg",
            f"ВИДЕО/SAM 0001_Б_2026-11-20_{str(batch)[:8].upper()}_001.mp4",
            f"ВИДЕО/_Неопределено_Без стороны_2026-11-20_{str(batch)[:8].upper()}_001.mp4",
        }
        only_sam=archive_pipeline.named_plan(run,batch,"Отчёт по выезду",sam="SAM 0001")
        assert len(only_sam.files)==2
        with zipfile.ZipFile(archives.prepare(run,None,plan.files)) as zipped:
            assert set(zipped.namelist())==members
    finally:
        cleanup.request(batch);cleanup.cleanup_one(batch)


def test_processing_date_uses_job_start_not_upload_date(sandbox):
    batch=_batch(sandbox)
    run=_job(sandbox,batch)
    model=paths.result_media_dir(run)
    source=model/"SAM 0001"/"one.jpg"
    source.parent.mkdir(parents=True,exist_ok=True)
    source.write_bytes(b"photo")
    from app.results.exporter import export
    manifest=export(paths.result_metadata_dir(run),[{"copy":str(source),"assigned_sam":"SAM 0001"}],run_id=run)
    try:
        with connect() as db:
            db.execute("UPDATE jobs SET started_at=%s WHERE id=%s",
                ("2026-11-21T21:30:00+00:00",run))
        plan=archive_pipeline.named_plan(run,batch,"Ночной выезд")
        assert plan.files[0][1]==f"SAM 0001/2026-11-22 — {str(batch)[:8].upper()}/Без стороны_one.jpg"
    finally:
        cleanup.request(batch);cleanup.cleanup_one(batch)


def test_report_folder_identity():
    from datetime import date
    from server.services.archive_layout import report_identity
    batch="a7f29b41-0000-4000-8000-000000000001"
    fallback=date(2026,12,16)
    a=report_identity("Декабрь/01.12.2026 Иван/IMG.jpg",fallback,batch)
    b=report_identity("Декабрь/01.12.2026 Пётр/IMG.jpg",fallback,batch)
    c=report_identity("Декабрь/2026-12-09/IMG.jpg",fallback,batch)
    assert a[0]==b[0]=="2026-12-01" and a[1]!=b[1]
    assert c[0]=="2026-12-09"
    assert a==report_identity("Декабрь/01.12.2026 Иван/extra/CLIP.mp4",fallback,batch)
    assert a[1]!=report_identity("Декабрь/01.12.2026 Иван/IMG.jpg",fallback,
        "b7f29b41-0000-4000-8000-000000000001")[1]
    assert report_identity("2026-12-01/IMG.jpg",fallback,batch)==("2026-12-01","A7F29B41")
    assert report_identity("Декабрь/31.02.2026/IMG.jpg",fallback,batch)==("2026-12-16","A7F29B41")
    assert report_identity("2026-12-01.jpg",fallback,batch)==("2026-12-16","A7F29B41")


def test_nested_reports_and_normalized_media_use_manifest_identity(tmp_path,monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from server.services import archive_layout
    batch="a7f29b41-0000-4000-8000-000000000001"
    uploads=[
        dict(id="1",target_path="/input/one",media_output_path="/normalized/one",
             filename="IMG.jpg",relative_path="Декабрь/01.12.2026 Иван/IMG.jpg"),
        dict(id="2",target_path="/input/two",media_output_path="/normalized/two",
             filename="IMG.jpg",relative_path="Декабрь/01.12.2026 Пётр/IMG.jpg"),
        dict(id="3",target_path="/input/three",media_output_path="/normalized/three",
             filename="CLIP.mov",relative_path="Декабрь/01.12.2026 Иван/CLIP.mov"),
        dict(id="4",target_path="/input/four",media_output_path=None,
             filename="IMG.jpg",relative_path="Декабрь/2026-12-09/IMG.jpg"),
    ]
    class DB:
        def execute(self,sql,params):
            if "FROM jobs" in sql:
                return SimpleNamespace(fetchone=lambda:dict(archive_date=date(2026,12,16)))
            if "FROM reference_constructions" in sql:
                return SimpleNamespace(fetchall=lambda:[dict(sam="SAM 0001",kind="standard",address="Адрес")])
            assert "batch_upload_manifest_files" in sql
            return SimpleNamespace(fetchall=lambda:uploads)
    monkeypatch.setattr(archive_layout,"result_media_dir",lambda *a,**kw:tmp_path)
    rows=[]
    for i,upload in enumerate(uploads):
        file=tmp_path/(str(i)+".jpg")
        file.write_bytes(b"data")
        rows.append(dict(copy=str(file),query=upload["media_output_path"] or upload["target_path"],
                         upload_id=str(i+1) if i!=1 else None,assigned_sam="SAM 0001" if i!=3 else "SAM 0002",
                         side="A",media_kind="video" if i==2 else "image",
                         export_name="CLIP.mp4" if i==2 else "IMG.jpg"))
    plan=archive_layout.build(DB(),"run",batch,"Декабрь",rows)
    names=[name for _,name in plan.files]
    a=archive_layout.report_identity(uploads[0]["relative_path"],date(2026,12,16),batch)[1]
    b=archive_layout.report_identity(uploads[1]["relative_path"],date(2026,12,16),batch)[1]
    d=archive_layout.report_identity(uploads[3]["relative_path"],date(2026,12,16),batch)[1]
    assert set(names)=={
        f"SAM 0001 — Адрес/2026-12-01 — {a}/A_IMG.jpg",
        f"SAM 0001 — Адрес/2026-12-01 — {b}/A_IMG.jpg",
        f"ВИДЕО/SAM 0001_A_2026-12-01_{a}_001.mp4",
        f"SAM 0002/2026-12-09 — {d}/A_IMG.jpg",
    }
    assert archive_layout.build(DB(),"other",batch,"Декабрь",rows).files==plan.files
    only=archive_layout.build(DB(),"run",batch,"Декабрь",rows,sam="SAM 0001")
    assert only.files==[item for item in plan.files if "SAM 0001" in item[1]]
