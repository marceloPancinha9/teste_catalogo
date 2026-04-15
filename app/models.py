from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class CatalogUpload(Base):
    __tablename__ = "catalog_uploads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    file_name: Mapped[str] = mapped_column(String(255))
    file_path: Mapped[str] = mapped_column(String(500))
    supplier_name: Mapped[str] = mapped_column(
        String(120), default="desconhecido"
    )
    status: Mapped[str] = mapped_column(String(50), default="processed")
    layout_fingerprint: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )

    items: Mapped[list["CatalogItem"]] = relationship(
        "CatalogItem", back_populates="catalog", cascade="all, delete-orphan"
    )
    generated_catalogs: Mapped[list["GeneratedCatalog"]] = relationship(
        "GeneratedCatalog",
        back_populates="source_catalog",
        cascade="all, delete-orphan",
    )
    extraction_runs: Mapped[list["ExtractionRun"]] = relationship(
        "ExtractionRun",
        back_populates="catalog",
        cascade="all, delete-orphan",
    )


class CatalogItem(Base):
    __tablename__ = "catalog_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    catalog_id: Mapped[int] = mapped_column(
        ForeignKey("catalog_uploads.id"), index=True
    )
    sku_ref: Mapped[str] = mapped_column(String(80), default="")
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="")
    colors: Mapped[str] = mapped_column(String(255), default="")
    fabric: Mapped[str] = mapped_column(String(255), default="")
    composition: Mapped[str] = mapped_column(String(255), default="")
    sizes: Mapped[str] = mapped_column(String(80), default="")
    factory_price: Mapped[float] = mapped_column(Float, default=0.0)
    new_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    selected: Mapped[bool] = mapped_column(Boolean, default=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.8)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    catalog: Mapped["CatalogUpload"] = relationship(
        "CatalogUpload", back_populates="items"
    )


class LayoutTemplate(Base):
    __tablename__ = "layout_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    supplier_guess: Mapped[str] = mapped_column(String(120), default="desconhecido")
    layout_fingerprint: Mapped[str] = mapped_column(
        String(255), unique=True, index=True
    )
    parser_config_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )


class GeneratedCatalog(Base):
    __tablename__ = "generated_catalogs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    source_catalog_id: Mapped[int] = mapped_column(
        ForeignKey("catalog_uploads.id"), index=True
    )
    output_pdf_path: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )

    source_catalog: Mapped["CatalogUpload"] = relationship(
        "CatalogUpload", back_populates="generated_catalogs"
    )


class GenerationJob(Base):
    __tablename__ = "generation_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    catalog_id: Mapped[int] = mapped_column(
        ForeignKey("catalog_uploads.id"), index=True
    )
    status: Mapped[str] = mapped_column(String(40), default="pending")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(String(255), default="")
    generated_catalog_id: Mapped[int | None] = mapped_column(
        ForeignKey("generated_catalogs.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )


class ExtractionRun(Base):
    __tablename__ = "extraction_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    catalog_id: Mapped[int] = mapped_column(
        ForeignKey("catalog_uploads.id"), index=True
    )
    extraction_method: Mapped[str] = mapped_column(String(80))
    template_match_type: Mapped[str] = mapped_column(String(40), default="new")
    quality_score: Mapped[float] = mapped_column(Float, default=0.0)
    ai_used: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )

    catalog: Mapped["CatalogUpload"] = relationship(
        "CatalogUpload", back_populates="extraction_runs"
    )
