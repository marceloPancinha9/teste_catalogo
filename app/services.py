import hashlib
import base64
import json
import os
import re
import textwrap
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import fitz
import httpx
from dotenv import load_dotenv
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

load_dotenv()


def compute_layout_fingerprint(pdf_path: Path) -> str:
    doc = fitz.open(pdf_path)
    first_page = doc[0].get_text("text") if doc.page_count else ""
    signature = f"{doc.page_count}|{first_page[:1200]}"
    return hashlib.sha256(signature.encode("utf-8")).hexdigest()


def build_layout_signature(pdf_path: Path) -> str:
    doc = fitz.open(pdf_path)
    snippets: list[str] = []
    for idx in range(min(5, doc.page_count)):
        page_text = doc[idx].get_text("text")
        normalized = " ".join(page_text.lower().split())
        snippets.append(normalized[:500])
    return " | ".join(snippets)


def similarity_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def money_to_float(value: str) -> float:
    normalized = value.replace("R$", "").replace(".", "").replace(",", ".").strip()
    try:
        return float(normalized)
    except ValueError:
        return 0.0


def float_to_brl(value: float) -> str:
    return f"R$ {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def extract_items_with_regex(pdf_path: Path, parser_config: dict[str, Any] | None = None) -> list[dict]:
    parser_config = parser_config or {}
    reference_labels = parser_config.get("reference_labels", ["Referência", "Referencia"])
    price_labels = parser_config.get("price_labels", [r"R\$"])
    colors_labels = parser_config.get("colors_labels", ["Disponível nas cores", "Disponivel nas cores"])
    fabric_labels = parser_config.get("fabric_labels", ["TECIDO"])
    composition_labels = parser_config.get("composition_labels", ["COMPOSIÇÃO", "COMPOSICAO"])
    sizes_labels = parser_config.get("sizes_labels", ["TAMANHO"])

    ref_pattern = "|".join(re.escape(label) for label in reference_labels)
    price_pattern = "|".join(price_labels)
    colors_pattern = "|".join(re.escape(label) for label in colors_labels)
    fabric_pattern = "|".join(re.escape(label) for label in fabric_labels)
    composition_pattern = "|".join(re.escape(label) for label in composition_labels)
    sizes_pattern = "|".join(re.escape(label) for label in sizes_labels)

    doc = fitz.open(pdf_path)
    content = "\n".join(page.get_text("text") for page in doc)

    product_blocks = re.split(rf"\n(?=[A-ZÀ-Úa-zà-ú].*?\n(?:{ref_pattern}):)", content)
    items: list[dict] = []

    for block in product_blocks:
        if not re.search(ref_pattern, block, flags=re.IGNORECASE):
            continue

        name_match = re.search(
            rf"^([^\n]{{3,80}})\n(?:{ref_pattern}):",
            block,
            flags=re.MULTILINE | re.IGNORECASE,
        )
        ref_match = re.search(
            rf"(?:{ref_pattern}):\s*([0-9A-Za-z]+)",
            block,
            flags=re.IGNORECASE,
        )
        desc_match = re.search(
            rf"(?:{ref_pattern}):[^\n]*\n(?:({colors_pattern}):[^\n]*\n)?(.+?)(?:\n--|\n({fabric_pattern})|\n({price_pattern}))",
            block,
            flags=re.DOTALL | re.IGNORECASE,
        )
        colors_match = re.search(rf"(?:{colors_pattern}):?\s*([^\n]+)", block, flags=re.IGNORECASE)
        fabric_match = re.search(rf"(?:{fabric_pattern})\s*([^\n]+)", block, flags=re.IGNORECASE)
        composition_match = re.search(
            rf"(?:{composition_pattern})\s*([^\n]+)",
            block,
            flags=re.IGNORECASE,
        )
        sizes_match = re.search(rf"(?:{sizes_pattern})\s*([^\n]+)", block, flags=re.IGNORECASE)
        price_match = re.search(rf"(?:{price_pattern})\s*([0-9\.,]+)", block, flags=re.IGNORECASE)

        name = name_match.group(1).strip() if name_match else ""
        sku_ref = ref_match.group(1).strip() if ref_match else ""
        description = (
            " ".join(desc_match.group(2).strip().split()) if desc_match else ""
        )
        colors = colors_match.group(1).strip() if colors_match else ""
        fabric = fabric_match.group(1).strip() if fabric_match else ""
        composition = composition_match.group(1).strip() if composition_match else ""
        sizes = sizes_match.group(1).strip() if sizes_match else ""
        factory_price = money_to_float(price_match.group(1)) if price_match else 0.0

        if not name or not sku_ref:
            continue

        items.append(
            {
                "sku_ref": sku_ref,
                "name": name,
                "description": description,
                "colors": colors,
                "fabric": fabric,
                "composition": composition,
                "sizes": sizes,
                "factory_price": factory_price,
                "confidence": 0.85 if factory_price > 0 else 0.7,
            }
        )

    dedup: dict[str, dict] = {}
    for item in items:
        key = f"{item['sku_ref']}::{item['name'].lower()}"
        existing = dedup.get(key)
        if not existing:
            dedup[key] = item
        else:
            # Keep richest record when product details are split across pages.
            for field in ["description", "colors", "fabric", "composition", "sizes"]:
                if not existing[field] and item[field]:
                    existing[field] = item[field]
            if existing["factory_price"] <= 0 and item["factory_price"] > 0:
                existing["factory_price"] = item["factory_price"]

    return list(dedup.values())


def evaluate_extraction_quality(items: list[dict]) -> float:
    if not items:
        return 0.0
    complete = 0
    for item in items:
        if item.get("name") and item.get("sku_ref") and item.get("factory_price", 0) > 0:
            complete += 1
    return complete / len(items)


def _extract_json_content(raw_text: str) -> dict[str, Any]:
    raw_text = raw_text.strip()
    if raw_text.startswith("```"):
        raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
        raw_text = re.sub(r"\s*```$", "", raw_text)
    json_start = raw_text.find("{")
    json_end = raw_text.rfind("}")
    if json_start == -1 or json_end == -1:
        raise ValueError("Resposta de IA sem JSON válido.")
    return json.loads(raw_text[json_start: json_end + 1])


def extract_items_with_ai(pdf_path: Path) -> tuple[list[dict], dict[str, Any]]:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return [], {}

    doc = fitz.open(pdf_path)
    text_chunks = [doc[i].get_text("text") for i in range(min(30, doc.page_count))]
    catalog_text = "\n".join(text_chunks)[:120000]

    prompt = """
Você extrai itens de catálogo de moda. Responda apenas JSON válido.
Schema:
{
  "items": [
    {
      "sku_ref": "string",
      "name": "string",
      "description": "string",
      "colors": "string",
      "fabric": "string",
      "composition": "string",
      "sizes": "string",
      "factory_price": number,
      "confidence": number
    }
  ],
  "parser_hints": {
    "reference_labels": ["Referência"],
    "price_labels": ["R\\$"],
    "colors_labels": ["Disponível nas cores"],
    "fabric_labels": ["TECIDO"],
    "composition_labels": ["COMPOSIÇÃO"],
    "sizes_labels": ["TAMANHO"]
  }
}
Se não houver campo, retornar string vazia, confidence entre 0 e 1.
"""

    payload = {
        "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": catalog_text},
        ],
        "temperature": 0,
    }
    headers = {"Authorization": f"Bearer {api_key}"}

    with httpx.Client(timeout=60) as client:
        response = client.post(
            "https://api.openai.com/v1/chat/completions",
            headers=headers,
            json=payload,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]

    data = _extract_json_content(content)
    items = data.get("items", [])
    parser_hints = data.get("parser_hints", {})
    normalized_items: list[dict] = []
    for item in items:
        normalized_items.append(
            {
                "sku_ref": str(item.get("sku_ref", "")).strip(),
                "name": str(item.get("name", "")).strip(),
                "description": str(item.get("description", "")).strip(),
                "colors": str(item.get("colors", "")).strip(),
                "fabric": str(item.get("fabric", "")).strip(),
                "composition": str(item.get("composition", "")).strip(),
                "sizes": str(item.get("sizes", "")).strip(),
                "factory_price": float(item.get("factory_price", 0) or 0),
                "confidence": float(item.get("confidence", 0.7) or 0.7),
            }
        )
    valid_items = [x for x in normalized_items if x["name"] and x["sku_ref"]]
    return valid_items, parser_hints


def extract_items_with_strategy(
    pdf_path: Path,
    parser_config: dict[str, Any] | None = None,
    allow_ai_fallback: bool = False,
) -> tuple[list[dict], str, dict[str, Any]]:
    parser_config = parser_config or {}
    regex_items = extract_items_with_regex(pdf_path, parser_config=parser_config)
    regex_quality = evaluate_extraction_quality(regex_items)
    min_quality = float(parser_config.get("minimum_quality", 0.6))

    if regex_items and regex_quality >= min_quality:
        return regex_items, "template_regex", parser_config

    if not allow_ai_fallback:
        return regex_items, "template_regex_low_confidence", parser_config

    ai_items, parser_hints = extract_items_with_ai(pdf_path)
    ai_quality = evaluate_extraction_quality(ai_items)
    if ai_items and ai_quality >= regex_quality:
        merged_config = {
            "minimum_quality": 0.6,
            "reference_labels": parser_hints.get("reference_labels", parser_config.get("reference_labels", ["Referência", "Referencia"])),
            "price_labels": parser_hints.get("price_labels", parser_config.get("price_labels", [r"R\$"])),
            "colors_labels": parser_hints.get("colors_labels", parser_config.get("colors_labels", ["Disponível nas cores", "Disponivel nas cores"])),
            "fabric_labels": parser_hints.get("fabric_labels", parser_config.get("fabric_labels", ["TECIDO"])),
            "composition_labels": parser_hints.get("composition_labels", parser_config.get("composition_labels", ["COMPOSIÇÃO", "COMPOSICAO"])),
            "sizes_labels": parser_hints.get("sizes_labels", parser_config.get("sizes_labels", ["TAMANHO"])),
            "learned_from_ai": True,
        }
        return ai_items, "ai_fallback", merged_config

    return regex_items, "template_regex_low_confidence", parser_config


def apply_margin(original_value: float, margin_percentage: float) -> float:
    result = original_value * (1 + (margin_percentage / 100))
    return round(result, 2)


def _normalize_for_match(value: str) -> str:
    normalized = value.lower()
    normalized = normalized.replace("ç", "c")
    normalized = normalized.replace("ã", "a").replace("á", "a")
    normalized = normalized.replace("â", "a").replace("à", "a")
    normalized = normalized.replace("é", "e").replace("ê", "e")
    normalized = normalized.replace("í", "i")
    normalized = normalized.replace("ó", "o").replace("ô", "o")
    normalized = normalized.replace("õ", "o").replace("ú", "u")
    return " ".join(normalized.split())


def _find_best_page_for_item(doc: fitz.Document, item: dict[str, Any]) -> int | None:
    item_ref = str(item.get("sku_ref", "")).strip()
    item_name = _normalize_for_match(str(item.get("name", "")).strip())
    item_name_tokens = [token for token in item_name.split() if len(token) > 2]

    best_page = None
    best_score = -1
    for page_index, page in enumerate(doc):
        page_text = _normalize_for_match(page.get_text("text"))
        score = 0
        if item_ref and item_ref in page_text:
            score += 12
        if item_name and item_name in page_text:
            score += 10
        if item_name_tokens:
            token_hits = sum(1 for token in item_name_tokens if token in page_text)
            score += min(token_hits, 8)
        if score > best_score:
            best_score = score
            best_page = page_index
    return best_page if best_score > 0 else None


def _extract_image_rects_from_page(page: fitz.Page) -> list[fitz.Rect]:
    page_dict = page.get_text("dict")
    page_area = max(page.rect.width * page.rect.height, 1)
    rects: list[fitz.Rect] = []
    for block in page_dict.get("blocks", []):
        if block.get("type") != 1:
            continue
        bbox = block.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        rect = fitz.Rect(*bbox)
        if rect.is_empty:
            continue
        area_ratio = (rect.width * rect.height) / page_area
        if area_ratio < 0.01:
            continue
        rects.append(rect)
    return rects


def _extract_image_rects_from_xrefs(page: fitz.Page) -> list[fitz.Rect]:
    page_area = max(page.rect.width * page.rect.height, 1)
    rects: list[fitz.Rect] = []
    for image in page.get_images(full=True):
        xref = image[0]
        for rect in page.get_image_rects(xref):
            if rect.is_empty:
                continue
            area_ratio = (rect.width * rect.height) / page_area
            if area_ratio < 0.01:
                continue
            rects.append(rect)
    return rects


def _merge_unique_rects(rects: list[fitz.Rect]) -> list[fitz.Rect]:
    unique: list[fitz.Rect] = []
    for rect in rects:
        is_duplicate = False
        for saved in unique:
            irect = rect.intersect(saved)
            overlap_area = max(irect.width * irect.height, 0)
            base_area = max(rect.width * rect.height, 1)
            if (overlap_area / base_area) > 0.9:
                is_duplicate = True
                break
        if not is_duplicate:
            unique.append(rect)
    return unique


def _rect_from_normalized(page_rect: fitz.Rect, values: list[float]) -> fitz.Rect | None:
    if len(values) != 4:
        return None
    x, y, w, h = values
    if any(not isinstance(v, (int, float)) for v in [x, y, w, h]):
        return None
    # Ignore malformed responses with non-normalized coordinates.
    if x < 0 or y < 0 or x > 1 or y > 1 or w <= 0 or h <= 0 or w > 1 or h > 1:
        return None
    x0 = page_rect.x0 + (page_rect.width * max(0.0, min(1.0, x)))
    y0 = page_rect.y0 + (page_rect.height * max(0.0, min(1.0, y)))
    x1 = x0 + (page_rect.width * max(0.01, min(1.0, w)))
    y1 = y0 + (page_rect.height * max(0.01, min(1.0, h)))
    rect = fitz.Rect(x0, y0, x1, y1)
    return rect.intersect(page_rect)


def _layout_detection_prompt() -> str:
    return (
        "Você é especialista em detectar regiões de foto em páginas de catálogo de moda. "
        "Retorne APENAS JSON válido com o schema: "
        '{"hero":[x,y,w,h],"thumbs":[[x,y,w,h],[x,y,w,h],[x,y,w,h]],"confidence":0.0}. '
        "As coordenadas são normalizadas entre 0 e 1. "
        "Ignore texto, preços e qualquer bloco textual. "
        "Se houver menos de 3 miniaturas, retorne apenas as existentes."
    )


def _detect_layout_with_openai(image_b64: str) -> dict[str, Any]:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return {}
    payload = {
        "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _layout_detection_prompt()},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{image_b64}",
                        },
                    },
                ],
            }
        ],
        "temperature": 0,
    }
    headers = {"Authorization": f"Bearer {api_key}"}
    with httpx.Client(timeout=40) as client:
        response = client.post(
            "https://api.openai.com/v1/chat/completions",
            headers=headers,
            json=payload,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
    return _extract_json_content(content)


def _detect_layout_with_gemini(image_b64: str) -> dict[str, Any]:
    """Layout via Gemini: prefer official google-genai SDK (see exemplos/gemini_code.py)."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    preferred_model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    fallback_models_raw = os.getenv(
        "GEMINI_MODEL_CANDIDATES",
        "gemini-2.5-flash,gemini-2.5-pro,gemini-2.0-flash",
    )
    if not api_key:
        return {}

    def _build_model_candidates() -> list[str]:
        values = [preferred_model]
        values.extend(part.strip() for part in fallback_models_raw.split(","))
        seen: set[str] = set()
        result: list[str] = []
        for value in values:
            if not value or value in seen:
                continue
            seen.add(value)
            result.append(value)
        return result

    def _via_rest(model_name: str) -> dict[str, Any]:
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": _layout_detection_prompt()},
                        {
                            "inline_data": {
                                "mime_type": "image/png",
                                "data": image_b64,
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {"temperature": 0},
        }
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            f"?key={api_key}"
        )
        try:
            with httpx.Client(timeout=40) as client:
                response = client.post(url, json=payload)
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            raise RuntimeError(
                f"Gemini REST retornou HTTP {status}. Verifique GEMINI_MODEL e permissao da API."
            ) from exc
        text = (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
        )
        return _extract_json_content(text)

    allow_rest_fallback = os.getenv("GEMINI_ALLOW_REST_FALLBACK", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    force_rest = os.getenv("GEMINI_USE_REST", "").strip().lower() in ("1", "true", "yes")
    model_candidates = _build_model_candidates()

    sdk_errors: list[str] = []
    if not force_rest:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            png_bytes = base64.b64decode(image_b64)
            for model_name in model_candidates:
                try:
                    response = client.models.generate_content(
                        model=model_name,
                        contents=[
                            types.Content(
                                role="user",
                                parts=[
                                    types.Part.from_bytes(
                                        mime_type="image/png",
                                        data=png_bytes,
                                    ),
                                    types.Part.from_text(text=_layout_detection_prompt()),
                                ],
                            )
                        ],
                        config=types.GenerateContentConfig(temperature=0),
                    )
                    text = (response.text or "").strip()
                    if text:
                        return _extract_json_content(text)
                except Exception as exc:
                    sdk_errors.append(f"{model_name}: {exc}")
        except ImportError:
            if not allow_rest_fallback:
                raise RuntimeError(
                    "Pacote google-genai nao encontrado no ambiente atual. "
                    "Instale com `pip install -r requirements.txt`."
                )

    if allow_rest_fallback or force_rest:
        rest_errors: list[str] = []
        for model_name in model_candidates:
            try:
                return _via_rest(model_name)
            except Exception as exc:
                rest_errors.append(f"{model_name}: {exc}")
        raise RuntimeError(
            "Gemini indisponivel para os modelos testados. "
            f"Tentados: {', '.join(model_candidates)}. "
            f"Erros REST: {' | '.join(rest_errors[:2])}"
        )

    raise RuntimeError(
        "Falha ao gerar layout com Gemini SDK para os modelos configurados. "
        f"Tentados: {', '.join(model_candidates)}. "
        f"Erros SDK: {' | '.join(sdk_errors[:2])}"
    )


def _detect_layout_template_with_ai(page: fitz.Page) -> dict[str, Any]:
    provider = os.getenv("AI_PROVIDER", "gemini").strip().lower()
    pix = page.get_pixmap(matrix=fitz.Matrix(1.4, 1.4), alpha=False)
    image_b64 = base64.b64encode(pix.tobytes("png")).decode("utf-8")
    if provider == "openai":
        return _detect_layout_with_openai(image_b64)
    return _detect_layout_with_gemini(image_b64)


def _layout_to_rects(layout_data: dict[str, Any], page_rect: fitz.Rect) -> list[fitz.Rect]:
    rects: list[fitz.Rect] = []
    hero = layout_data.get("hero", [])
    hero_rect = _rect_from_normalized(page_rect, hero) if isinstance(hero, list) else None
    if hero_rect and not hero_rect.is_empty:
        rects.append(hero_rect)
    thumbs = layout_data.get("thumbs", [])
    if isinstance(thumbs, list):
        for thumb in thumbs[:3]:
            if not isinstance(thumb, list):
                continue
            rect = _rect_from_normalized(page_rect, thumb)
            if rect and not rect.is_empty:
                rects.append(rect)
    return rects


def _regions_from_ai_layout(
    layout_data: dict[str, Any],
    page_rect: fitz.Rect,
) -> tuple[fitz.Rect | None, list[fitz.Rect]]:
    hero_values = layout_data.get("hero", [])
    hero_rect = _rect_from_normalized(page_rect, hero_values) if isinstance(hero_values, list) else None
    thumbs_rects: list[fitz.Rect] = []
    thumbs_values = layout_data.get("thumbs", [])
    if isinstance(thumbs_values, list):
        for thumb in thumbs_values[:3]:
            if not isinstance(thumb, list):
                continue
            rect = _rect_from_normalized(page_rect, thumb)
            if rect and not rect.is_empty:
                thumbs_rects.append(rect)
    thumbs_rects = sorted(thumbs_rects, key=lambda rect: rect.x0)
    return hero_rect, thumbs_rects


def _pick_catalog_regions(
    image_rects: list[fitz.Rect],
    page_rect: fitz.Rect,
) -> tuple[fitz.Rect | None, list[fitz.Rect]]:
    if not image_rects:
        return None, []

    # Prioritize rectangles that look like product photos, not full-page background.
    page_area = max(page_rect.width * page_rect.height, 1)
    candidates: list[fitz.Rect] = []
    for rect in image_rects:
        area_ratio = (rect.width * rect.height) / page_area
        if area_ratio > 0.92:
            # Usually this is a flattened full-page image (contains text + photos).
            continue
        if rect.height < page_rect.height * 0.12:
            continue
        candidates.append(rect)

    source_rects = candidates if candidates else []
    if not source_rects:
        return None, []

    sorted_by_area = sorted(
        source_rects,
        key=lambda rect: rect.width * rect.height,
        reverse=True,
    )

    # Catalog pattern target: 1 larger "hero" in upper section + 3 smaller thumbs below.
    upper_half_limit = page_rect.y0 + (page_rect.height * 0.65)
    hero_candidates = [
        rect
        for rect in sorted_by_area
        if rect.y0 <= upper_half_limit and rect.width >= page_rect.width * 0.2
    ]
    hero = hero_candidates[0] if hero_candidates else sorted_by_area[0]

    # First, prefer thumbs clearly below hero and smaller than hero.
    thumbs: list[fitz.Rect] = []
    for rect in sorted_by_area:
        if rect == hero:
            continue
        if rect.y0 < hero.y1 - (page_rect.height * 0.03):
            continue
        if rect.width >= hero.width * 0.9:
            continue
        if rect.height >= hero.height * 0.75:
            continue
        thumbs.append(rect)

    # If still missing thumbs, recover using lower-page small blocks.
    if len(thumbs) < 3:
        for rect in sorted_by_area:
            if rect == hero or rect in thumbs:
                continue
            if rect.y0 < page_rect.y0 + (page_rect.height * 0.45):
                continue
            if rect.width > page_rect.width * 0.5:
                continue
            thumbs.append(rect)
            if len(thumbs) >= 3:
                break

    # Keep the three best thumb candidates and sort left-to-right.
    thumbs = sorted(
        thumbs,
        key=lambda rect: (rect.width * rect.height),
        reverse=True,
    )[:3]
    thumbs = sorted(thumbs, key=lambda rect: rect.x0)
    return hero, thumbs


def _get_page_regions_with_fallback(
    page: fitz.Page,
    use_ai: bool = True,
) -> tuple[fitz.Rect, list[fitz.Rect]]:
    provider = os.getenv("AI_PROVIDER", "gemini").strip().lower()
    has_openai = bool(os.getenv("OPENAI_API_KEY", "").strip())
    has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
    ai_available = (provider == "openai" and has_openai) or (
        provider != "openai" and has_gemini
    )
    ai_strict_layout = os.getenv("AI_STRICT_LAYOUT", "true").strip().lower() in (
        "1",
        "true",
        "yes",
    )

    native_rects = _merge_unique_rects(
        _extract_image_rects_from_page(page) + _extract_image_rects_from_xrefs(page)
    )

    # 1) Prioritize AI when available.
    if use_ai and ai_available:
        try:
            layout_data = _detect_layout_template_with_ai(page)
            hero_rect, thumbs_rects = _regions_from_ai_layout(layout_data, page.rect)
            if hero_rect:
                # Complement missing thumbs with native rectangles when needed.
                if len(thumbs_rects) < 3:
                    native_hero, native_thumbs = _pick_catalog_regions(native_rects, page.rect)
                    if native_hero:
                        for rect in native_thumbs:
                            if len(thumbs_rects) >= 3:
                                break
                            duplicate = any(
                                rect.intersect(saved).get_area() / max(rect.get_area(), 1) > 0.8
                                for saved in thumbs_rects
                            )
                            if not duplicate:
                                thumbs_rects.append(rect)
                        thumbs_rects = sorted(thumbs_rects[:3], key=lambda rect: rect.x0)
                return hero_rect, thumbs_rects
            if ai_strict_layout:
                raise ValueError("IA nao retornou hero valido para esta pagina.")
        except Exception:
            if ai_strict_layout:
                raise

    # 2) Native PDF image blocks.
    hero_rect, thumbs_rects = _pick_catalog_regions(native_rects, page.rect)
    if hero_rect:
        return hero_rect, thumbs_rects

    # 3) Final fallback keeps generation stable.
    return _heuristic_catalog_regions(page.rect)


def _heuristic_catalog_regions(page_rect: fitz.Rect) -> tuple[fitz.Rect, list[fitz.Rect]]:
    # Fallback tuned for fashion catalog pages when image blocks are flattened.
    hero = fitz.Rect(
        page_rect.x0 + page_rect.width * 0.22,
        page_rect.y0 + page_rect.height * 0.07,
        page_rect.x0 + page_rect.width * 0.78,
        page_rect.y0 + page_rect.height * 0.60,
    )
    thumbs: list[fitz.Rect] = []
    thumb_top = page_rect.y0 + page_rect.height * 0.62
    thumb_bottom = page_rect.y0 + page_rect.height * 0.80
    start_x = page_rect.x0 + page_rect.width * 0.22
    total_width = page_rect.width * 0.56
    gap = page_rect.width * 0.012
    thumb_width = (total_width - (2 * gap)) / 3
    for index in range(3):
        x0 = start_x + index * (thumb_width + gap)
        thumbs.append(
            fitz.Rect(
                x0,
                thumb_top,
                x0 + thumb_width,
                thumb_bottom,
            )
        )
    return hero, thumbs


def _render_rect_clip(
    page: fitz.Page,
    rect: fitz.Rect,
    output_path: Path,
    zoom: float = 2.0,
) -> None:
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=rect, alpha=False)
    pix.save(str(output_path))


def build_item_preview_images(
    source_pdf_path: Path,
    items: list[dict[str, Any]],
    output_dir: Path,
    progress_callback: Any | None = None,
) -> dict[str, dict[str, Any]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(source_pdf_path)
    image_map: dict[str, dict[str, Any]] = {}
    item_page_indexes: list[int | None] = []
    for item in items:
        page_index = _find_best_page_for_item(doc, item)
        item_page_indexes.append(page_index)

    unique_page_indexes = sorted({idx for idx in item_page_indexes if idx is not None})
    total_steps = max(1, len(unique_page_indexes) + len(items))
    completed_steps = 0
    page_regions_cache: dict[int, tuple[fitz.Rect, list[fitz.Rect]]] = {}

    for page_index in unique_page_indexes:
        page = doc[page_index]
        page_regions_cache[page_index] = _get_page_regions_with_fallback(page, use_ai=True)
        completed_steps += 1
        if progress_callback:
            progress_callback(completed_steps, total_steps)

    for item, page_index in zip(items, item_page_indexes):
        if page_index is None:
            completed_steps += 1
            if progress_callback:
                progress_callback(completed_steps, total_steps)
            continue
        page = doc[page_index]
        hero_rect, thumbs_rects = page_regions_cache.get(
            page_index,
            _heuristic_catalog_regions(page.rect),
        )

        item_key = f"{item.get('sku_ref', '')}::{item.get('name', '')}"
        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", item.get("name", "item"))[:48]
        hero_path = None
        thumbs_paths: list[str] = []

        if hero_rect and not hero_rect.is_empty:
            hero_output_path = output_dir / f"{page_index}_{safe_name}_hero.png"
            _render_rect_clip(page, hero_rect, hero_output_path, zoom=2.0)
            hero_path = str(hero_output_path)

        for thumb_index, thumb_rect in enumerate(thumbs_rects, start=1):
            if thumb_rect.is_empty:
                continue
            thumb_output_path = output_dir / (
                f"{page_index}_{safe_name}_thumb_{thumb_index}.png"
            )
            _render_rect_clip(page, thumb_rect, thumb_output_path, zoom=2.0)
            thumbs_paths.append(str(thumb_output_path))

        image_map[item_key] = {
            "hero": hero_path,
            "thumbs": thumbs_paths,
        }
        completed_steps += 1
        if progress_callback:
            progress_callback(completed_steps, total_steps)
    return image_map


def _draw_wrapped_text(
    pdf: canvas.Canvas,
    text: str,
    x: float,
    start_y: float,
    max_chars: int,
    line_height: int = 14,
    max_lines: int = 5,
) -> float:
    lines = textwrap.wrap(text, width=max_chars)[:max_lines]
    y_pos = start_y
    for line in lines:
        pdf.drawString(x, y_pos, line)
        y_pos -= line_height
    return y_pos


def generate_catalog_pdf(
    output_path: Path,
    catalog_name: str,
    items: list[dict],
    source_pdf_path: Path | None = None,
    image_output_dir: Path | None = None,
    preview_progress_callback: Any | None = None,
    render_progress_callback: Any | None = None,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if image_output_dir is None:
        image_output_dir = output_path.parent / "preview_images"

    image_map: dict[str, dict[str, Any]] = {}
    if source_pdf_path and source_pdf_path.exists():
        image_map = build_item_preview_images(
            source_pdf_path,
            items,
            image_output_dir,
            progress_callback=preview_progress_callback,
        )

    pdf = canvas.Canvas(str(output_path), pagesize=A4)
    width, height = A4

    pdf.setTitle(f"Catálogo Gerado - {catalog_name}")
    if source_pdf_path and source_pdf_path.exists():
        source_doc = fitz.open(source_pdf_path)
        cover_page = source_doc[0]
        cover_pix = cover_page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
        cover_path = output_path.parent / f"{output_path.stem}_cover.png"
        cover_pix.save(str(cover_path))
        pdf.drawImage(
            str(cover_path),
            0,
            0,
            width=width,
            height=height,
            preserveAspectRatio=True,
            anchor="c",
            mask="auto",
        )
        pdf.setFillColorRGB(0.1, 0.22, 0.36)
        pdf.roundRect(width - 220, 28, 190, 24, 6, fill=1, stroke=0)
        pdf.setFillColorRGB(1, 1, 1)
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(width - 212, 36, "Gerado pelo Sistema de Catálogos")
    else:
        pdf.setFillColorRGB(0.95, 0.97, 1.0)
        pdf.rect(0, 0, width, height, fill=1, stroke=0)
        pdf.setFillColorRGB(0.18, 0.3, 0.45)
        pdf.setFont("Helvetica-Bold", 24)
        pdf.drawString(50, height - 90, "Catálogo Atualizado")
        pdf.setFont("Helvetica-Bold", 16)
        pdf.drawString(50, height - 120, catalog_name)
        pdf.setFont("Helvetica", 10)
        pdf.drawString(50, height - 142, f"Itens selecionados: {len(items)}")
    pdf.showPage()

    total_items = len(items)
    for index, item in enumerate(items, start=1):
        pdf.setFillColorRGB(0.97, 0.98, 1.0)
        pdf.rect(0, 0, width, height, fill=1, stroke=0)

        margin = 24
        card_width = width - (2 * margin)
        card_height = height - (2 * margin)
        pdf.setFillColorRGB(1, 1, 1)
        pdf.roundRect(margin, margin, card_width, card_height, 14, fill=1, stroke=0)

        item_key = f"{item.get('sku_ref', '')}::{item.get('name', '')}"
        image_info = image_map.get(item_key, {})
        hero_image_path = image_info.get("hero")
        thumb_paths = image_info.get("thumbs", [])
        image_x = margin + 12
        image_y = height - 430
        image_width = card_width - 24
        image_height = 340
        if hero_image_path and Path(hero_image_path).exists():
            pdf.drawImage(
                hero_image_path,
                image_x,
                image_y,
                width=image_width,
                height=image_height,
                preserveAspectRatio=True,
                anchor="c",
                mask="auto",
            )
        else:
            pdf.setFillColorRGB(0.92, 0.95, 0.98)
            pdf.roundRect(image_x, image_y, image_width, image_height, 10, fill=1, stroke=0)
            pdf.setFillColorRGB(0.43, 0.53, 0.65)
            pdf.setFont("Helvetica", 11)
            pdf.drawCentredString(width / 2, image_y + (image_height / 2), "Imagem não encontrada")

        info_y = image_y - 20
        pdf.setFillColorRGB(0.16, 0.24, 0.36)
        pdf.setFont("Helvetica-Bold", 16)
        pdf.drawString(margin + 20, info_y, f"{item['name']} ({item['sku_ref']})")
        pdf.setFillColorRGB(0.1, 0.25, 0.44)
        pdf.setFont("Helvetica-Bold", 16)
        pdf.drawRightString(
            margin + card_width - 20,
            info_y,
            float_to_brl(item["new_price"]),
        )
        info_y -= 28

        if item.get("description"):
            pdf.setFont("Helvetica-Bold", 10)
            pdf.drawString(margin + 20, info_y, "Descrição")
            info_y -= 14
            pdf.setFont("Helvetica", 10)
            info_y = _draw_wrapped_text(
                pdf,
                item["description"],
                margin + 20,
                info_y,
                max_chars=105,
                max_lines=4,
            )
            info_y -= 3

        technical_text = " | ".join(
            [
                f"Tecido: {item.get('fabric', '-') or '-'}",
                f"Composição: {item.get('composition', '-') or '-'}",
                f"Tamanhos: {item.get('sizes', '-') or '-'}",
            ]
        )
        pdf.setFont("Helvetica", 10)
        pdf.setFillColorRGB(0.19, 0.29, 0.43)
        info_y = _draw_wrapped_text(
            pdf,
            technical_text,
            margin + 20,
            info_y,
            max_chars=105,
            max_lines=2,
        )

        # Thumbnails below text, like the original catalog visual flow.
        if thumb_paths:
            thumb_gap = 4
            thumb_width = (image_width - (2 * thumb_gap)) / 3
            thumb_height = 96
            thumb_y = max(margin + 12, info_y - 110)
            for thumb_index in range(min(3, len(thumb_paths))):
                thumb_x = image_x + (thumb_index * (thumb_width + thumb_gap))
                thumb_path = thumb_paths[thumb_index]
                if Path(thumb_path).exists():
                    pdf.drawImage(
                        thumb_path,
                        thumb_x,
                        thumb_y,
                        width=thumb_width,
                        height=thumb_height,
                        preserveAspectRatio=True,
                        anchor="c",
                        mask="auto",
                    )
        pdf.showPage()
        if render_progress_callback:
            render_progress_callback(index, total_items)

    pdf.save()
