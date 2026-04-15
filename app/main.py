import json
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi import Request
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.database import Base, SessionLocal, engine, get_db
from app.models import (
    CatalogItem,
    CatalogUpload,
    ExtractionRun,
    GeneratedCatalog,
    GenerationJob,
    LayoutTemplate,
)
from app.services import (
    apply_margin,
    build_layout_signature,
    compute_layout_fingerprint,
    evaluate_extraction_quality,
    extract_items_with_strategy,
    generate_catalog_pdf,
    similarity_ratio,
)

BASE_DIR = Path(__file__).resolve().parent.parent
MEDIA_DIR = BASE_DIR / "app" / "media"
UPLOADS_DIR = MEDIA_DIR / "uploads"
GENERATED_DIR = MEDIA_DIR / "generated"

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
GENERATED_DIR.mkdir(parents=True, exist_ok=True)

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Catálogo POC", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
app.mount("/media", StaticFiles(directory=str(MEDIA_DIR)), name="media")
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


class ItemUpdatePayload(BaseModel):
    selected: bool | None = None
    name: str | None = None
    description: str | None = None
    new_price: float | None = Field(default=None, ge=0)


class MarginPayload(BaseModel):
    margin_percentage: float = Field(..., ge=-100, le=1000)
    only_selected: bool = True


def item_to_dict(item: CatalogItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "catalog_id": item.catalog_id,
        "sku_ref": item.sku_ref,
        "name": item.name,
        "description": item.description,
        "colors": item.colors,
        "fabric": item.fabric,
        "composition": item.composition,
        "sizes": item.sizes,
        "factory_price": item.factory_price,
        "new_price": item.new_price,
        "selected": item.selected,
        "confidence": item.confidence,
    }


def _update_job_progress(
    db: Session,
    job_id: int,
    progress: int,
    message: str,
    status: str | None = None,
) -> None:
    job = db.query(GenerationJob).filter(GenerationJob.id == job_id).first()
    if not job:
        return
    job.progress = max(0, min(100, int(progress)))
    job.message = message
    if status:
        job.status = status
    job.updated_at = datetime.utcnow()
    db.commit()


def _process_generation_job(job_id: int, catalog_id: int) -> None:
    db = SessionLocal()
    try:
        _update_job_progress(db, job_id, 5, "Validando catálogo...", "processing")
        catalog = db.query(CatalogUpload).filter(CatalogUpload.id == catalog_id).first()
        if not catalog:
            _update_job_progress(db, job_id, 100, "Catálogo não encontrado.", "failed")
            return

        selected_items = (
            db.query(CatalogItem)
            .filter(CatalogItem.catalog_id == catalog_id, CatalogItem.selected.is_(True))
            .all()
        )
        if not selected_items:
            _update_job_progress(db, job_id, 100, "Nenhum item selecionado.", "failed")
            return

        invalid_items = [item.name for item in selected_items if item.new_price is None]
        if invalid_items:
            _update_job_progress(
                db,
                job_id,
                100,
                "Todos os itens selecionados precisam de novo preço.",
                "failed",
            )
            return

        _update_job_progress(db, job_id, 20, "Preparando itens para geracao...")
        payload_items = [
            {
                "sku_ref": i.sku_ref,
                "name": i.name,
                "description": i.description,
                "factory_price": i.factory_price,
                "new_price": i.new_price,
                "fabric": i.fabric,
                "composition": i.composition,
                "sizes": i.sizes,
            }
            for i in selected_items
        ]

        output_name = (
            f"catalogo_gerado_{catalog_id}_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}.pdf"
        )
        output_path = GENERATED_DIR / output_name
        preview_dir = MEDIA_DIR / "crops" / output_path.stem

        def preview_progress_callback(done: int, total: int) -> None:
            if total <= 0:
                return
            progress_value = 25 + int((done / total) * 45)
            _update_job_progress(
                db,
                job_id,
                progress_value,
                f"Processando imagens com IA ({done}/{total})...",
            )

        def render_progress_callback(done: int, total: int) -> None:
            if total <= 0:
                return
            progress_value = 70 + int((done / total) * 25)
            _update_job_progress(
                db,
                job_id,
                progress_value,
                f"Montando PDF final ({done}/{total})...",
            )

        _update_job_progress(db, job_id, 25, "Iniciando processamento de imagens...")
        generate_catalog_pdf(
            output_path,
            catalog.file_name,
            payload_items,
            source_pdf_path=Path(catalog.file_path),
            image_output_dir=preview_dir,
            preview_progress_callback=preview_progress_callback,
            render_progress_callback=render_progress_callback,
        )

        generated = GeneratedCatalog(
            source_catalog_id=catalog.id,
            output_pdf_path=str(output_path),
        )
        db.add(generated)
        db.commit()
        db.refresh(generated)

        job = db.query(GenerationJob).filter(GenerationJob.id == job_id).first()
        if job:
            job.status = "completed"
            job.progress = 100
            job.message = "Catálogo gerado com sucesso."
            job.generated_catalog_id = generated.id
            job.updated_at = datetime.utcnow()
            db.commit()
    except Exception as exc:
        _update_job_progress(db, job_id, 100, f"Falha ao gerar PDF: {exc}", "failed")
    finally:
        db.close()


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.post("/api/catalogs/upload")
async def upload_catalog(file: UploadFile = File(...), db: Session = Depends(get_db)):
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Somente PDF é permitido.")

    timestamp = datetime.utcnow().strftime("%Y%m%d%H%M%S")
    output_name = f"{timestamp}_{file.filename}"
    output_path = UPLOADS_DIR / output_name

    with output_path.open("wb") as upload_target:
        upload_target.write(await file.read())

    fingerprint = compute_layout_fingerprint(output_path)
    signature = build_layout_signature(output_path)
    template = db.query(LayoutTemplate).filter(LayoutTemplate.layout_fingerprint == fingerprint).first()

    template_match_type = "exact"
    if not template:
        best_similarity = 0.0
        for candidate in db.query(LayoutTemplate).all():
            candidate_config = json.loads(candidate.parser_config_json or "{}")
            candidate_signature = candidate_config.get("layout_signature", "")
            ratio = similarity_ratio(signature, candidate_signature)
            if ratio > best_similarity and ratio >= 0.78:
                best_similarity = ratio
                template = candidate
        template_match_type = "similar" if template else "new"

    parser_config: dict[str, Any] = {}
    if template:
        parser_config = json.loads(template.parser_config_json or "{}")

    allow_ai_fallback = template is None
    items, extraction_method, learned_config = extract_items_with_strategy(
        output_path,
        parser_config=parser_config,
        allow_ai_fallback=allow_ai_fallback,
    )
    if not items:
        raise HTTPException(
            status_code=422,
            detail="Não foi possível extrair itens do catálogo. Verifique o PDF.",
        )

    if not template:
        merged_config = {
            "layout_signature": signature,
            "minimum_quality": 0.6,
            **(learned_config or {}),
        }
        template = LayoutTemplate(
            supplier_guess="desconhecido",
            layout_fingerprint=fingerprint,
            parser_config_json=json.dumps(merged_config, ensure_ascii=True),
        )
        db.add(template)
    else:
        current_config = json.loads(template.parser_config_json or "{}")
        current_config["layout_signature"] = signature
        current_config["last_extraction_method"] = extraction_method
        if learned_config:
            current_config.update(learned_config)
        template.parser_config_json = json.dumps(current_config, ensure_ascii=True)

    catalog = CatalogUpload(
        file_name=file.filename,
        file_path=str(output_path),
        supplier_name="desconhecido",
        status="processed",
        layout_fingerprint=fingerprint,
    )
    db.add(catalog)
    db.flush()

    for row in items:
        db.add(
            CatalogItem(
                catalog_id=catalog.id,
                sku_ref=row["sku_ref"],
                name=row["name"],
                description=row["description"],
                colors=row["colors"],
                fabric=row["fabric"],
                composition=row["composition"],
                sizes=row["sizes"],
                factory_price=row["factory_price"],
                new_price=round(row["factory_price"], 2) if row["factory_price"] else None,
                selected=True,
                confidence=row["confidence"],
            )
        )

    quality_score = evaluate_extraction_quality(items)
    extraction_run = ExtractionRun(
        catalog_id=catalog.id,
        extraction_method=extraction_method,
        template_match_type=template_match_type,
        quality_score=round(quality_score, 4),
        ai_used=extraction_method == "ai_fallback",
    )
    db.add(extraction_run)

    template.last_used_at = datetime.utcnow()
    db.commit()

    return {
        "catalog_id": catalog.id,
        "file_name": catalog.file_name,
        "items_count": len(items),
        "layout_fingerprint": fingerprint,
        "extraction_method": extraction_method,
        "template_match_type": template_match_type,
        "quality_score": round(quality_score, 4),
        "ai_used": extraction_method == "ai_fallback",
    }


@app.get("/api/catalogs")
def list_catalogs(db: Session = Depends(get_db)):
    catalogs = db.query(CatalogUpload).order_by(desc(CatalogUpload.created_at)).all()
    payload = []
    for c in catalogs:
        latest_run = (
            db.query(ExtractionRun)
            .filter(ExtractionRun.catalog_id == c.id)
            .order_by(desc(ExtractionRun.created_at))
            .first()
        )
        payload.append(
            {
                "id": c.id,
                "file_name": c.file_name,
                "status": c.status,
                "created_at": c.created_at.isoformat(),
                "items_count": len(c.items),
                "observability": {
                    "extraction_method": latest_run.extraction_method if latest_run else "unknown",
                    "template_match_type": latest_run.template_match_type if latest_run else "unknown",
                    "quality_score": latest_run.quality_score if latest_run else 0.0,
                    "ai_used": latest_run.ai_used if latest_run else False,
                    "processed_at": latest_run.created_at.isoformat() if latest_run else None,
                },
            }
        )
    return payload


@app.get("/api/catalogs/{catalog_id}/items")
def list_items(catalog_id: int, db: Session = Depends(get_db)):
    catalog = db.query(CatalogUpload).filter(CatalogUpload.id == catalog_id).first()
    if not catalog:
        raise HTTPException(status_code=404, detail="Catálogo não encontrado.")
    return [item_to_dict(item) for item in catalog.items]


@app.get("/api/catalogs/{catalog_id}/observability")
def catalog_observability(catalog_id: int, db: Session = Depends(get_db)):
    catalog = db.query(CatalogUpload).filter(CatalogUpload.id == catalog_id).first()
    if not catalog:
        raise HTTPException(status_code=404, detail="Catálogo não encontrado.")

    runs = (
        db.query(ExtractionRun)
        .filter(ExtractionRun.catalog_id == catalog_id)
        .order_by(desc(ExtractionRun.created_at))
        .all()
    )
    return {
        "catalog_id": catalog_id,
        "runs": [
            {
                "id": run.id,
                "extraction_method": run.extraction_method,
                "template_match_type": run.template_match_type,
                "quality_score": run.quality_score,
                "ai_used": run.ai_used,
                "created_at": run.created_at.isoformat(),
            }
            for run in runs
        ],
    }


@app.patch("/api/items/{item_id}")
def update_item(item_id: int, payload: ItemUpdatePayload, db: Session = Depends(get_db)):
    item = db.query(CatalogItem).filter(CatalogItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item não encontrado.")

    if payload.selected is not None:
        item.selected = payload.selected
    if payload.name is not None:
        item.name = payload.name.strip()
    if payload.description is not None:
        item.description = payload.description.strip()
    if payload.new_price is not None:
        item.new_price = round(payload.new_price, 2)

    db.commit()
    db.refresh(item)
    return item_to_dict(item)


@app.post("/api/catalogs/{catalog_id}/apply-margin")
def apply_margin_batch(catalog_id: int, payload: MarginPayload, db: Session = Depends(get_db)):
    query = db.query(CatalogItem).filter(CatalogItem.catalog_id == catalog_id)
    if payload.only_selected:
        query = query.filter(CatalogItem.selected.is_(True))
    items = query.all()

    if not items:
        raise HTTPException(status_code=404, detail="Nenhum item encontrado para reajuste.")

    updated = 0
    for item in items:
        if item.factory_price <= 0:
            continue
        item.new_price = apply_margin(item.factory_price, payload.margin_percentage)
        updated += 1

    db.commit()
    return {"updated_items": updated, "margin_percentage": payload.margin_percentage}


@app.post("/api/catalogs/{catalog_id}/generate")
def generate_catalog(
    catalog_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    catalog = db.query(CatalogUpload).filter(CatalogUpload.id == catalog_id).first()
    if not catalog:
        raise HTTPException(status_code=404, detail="Catálogo não encontrado.")
    job = GenerationJob(
        catalog_id=catalog_id,
        status="pending",
        progress=0,
        message="Job criado, aguardando processamento...",
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    background_tasks.add_task(_process_generation_job, job.id, catalog_id)
    return {
        "job_id": job.id,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
    }


@app.get("/api/generation-jobs/{job_id}")
def get_generation_job(job_id: int, db: Session = Depends(get_db)):
    job = db.query(GenerationJob).filter(GenerationJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    download_url = None
    if job.generated_catalog_id:
        download_url = f"/api/generated/{job.generated_catalog_id}/download"
    return {
        "job_id": job.id,
        "catalog_id": job.catalog_id,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
        "generated_catalog_id": job.generated_catalog_id,
        "download_url": download_url,
        "updated_at": job.updated_at.isoformat(),
    }


@app.get("/api/generated")
def list_generated_catalogs(db: Session = Depends(get_db)):
    generated = db.query(GeneratedCatalog).order_by(desc(GeneratedCatalog.created_at)).all()
    return [
        {
            "id": g.id,
            "source_catalog_id": g.source_catalog_id,
            "source_file_name": g.source_catalog.file_name if g.source_catalog else "-",
            "created_at": g.created_at.isoformat(),
            "download_url": f"/api/generated/{g.id}/download",
        }
        for g in generated
    ]


@app.get("/api/generated/{generated_id}/download")
def download_generated_catalog(generated_id: int, db: Session = Depends(get_db)):
    generated = db.query(GeneratedCatalog).filter(GeneratedCatalog.id == generated_id).first()
    if not generated:
        raise HTTPException(status_code=404, detail="Catálogo gerado não encontrado.")
    file_path = Path(generated.output_pdf_path)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Arquivo PDF não encontrado.")
    return FileResponse(
        path=file_path,
        filename=file_path.name,
        media_type="application/pdf",
    )
