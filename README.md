# POC - Catalogo Inteligente

Sistema para processar catalogos PDF de fornecedores e gerar um novo catalogo com precos editados.

## Funcionalidades

- Upload de catalogo em PDF.
- Extracao de itens (nome, descricao, referencia, preco de fabrica e atributos).
- Edicao de itens e definicao de novo preco.
- Reajuste em lote por margem percentual.
- Geracao assincrona de novo PDF com barra de progresso.
- Consulta de catalogos enviados, observabilidade da extracao e catalogos gerados.

## Stack

- Backend: FastAPI
- Banco: SQLite
- Frontend: HTML + Tailwind + JavaScript
- Leitura PDF: PyMuPDF
- Geracao PDF: ReportLab
- IA: Gemini e OpenAI (configuravel)

## Como rodar localmente

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Acesse `http://127.0.0.1:8000`.

## Estrutura e persistencia

- Sem login/autenticacao.
- Dados locais em SQLite (`app.db`).
- Midias locais em `app/media/` (uploads, crops e PDFs gerados).
- Estrutura pronta para migrar storage local para bucket no futuro.

## Fluxo da geracao de catalogo

1. Usuario seleciona itens e ajusta novo preco.
2. Job assincrono inicia e reporta progresso.
3. Sistema detecta imagens por item (priorizando IA quando disponivel).
4. Sistema monta PDF final com capa + paginas de produto.
5. PDF fica disponivel para download na tela de catalogos gerados.

## Extracao de itens e observabilidade

- O sistema usa `layout_fingerprint` para reconhecer layouts recorrentes.
- Para extracao textual, usa estrategia por regex/template.
- Quando o layout e novo ou a qualidade e baixa, pode usar fallback por IA.
- Metadados da execucao (metodo, qualidade, template match) ficam registrados.

## Configuracao de IA (`.env`)

O projeto usa `.env` na raiz para escolher o provedor e configurar modelos/chaves.

Exemplo:

```env
AI_PROVIDER=gemini

# Gemini
GEMINI_API_KEY=
GEMINI_MODEL=gemini-2.5-flash
GEMINI_MODEL_CANDIDATES=gemini-2.5-flash,gemini-2.5-pro
GEMINI_ALLOW_REST_FALLBACK=false
GEMINI_USE_REST=false

# OpenAI (opcional)
OPENAI_API_KEY=
OPENAI_MODEL=gpt-4o-mini

# Forca validacao estrita de hero via IA
AI_STRICT_LAYOUT=true
```

### Notas importantes sobre Gemini

- Alguns modelos antigos podem retornar `404 NOT_FOUND` para contas novas.
- Se isso ocorrer, atualize `GEMINI_MODEL` para um modelo disponivel na sua conta.
- O sistema pode tentar modelos candidatos em `GEMINI_MODEL_CANDIDATES`.

## Como funciona o recorte de imagens

- O sistema identifica um bloco principal (`hero`) e ate 3 miniaturas (`thumbs`) por pagina de item.
- Com IA habilitada, o recorte prioriza a resposta do modelo.
- Se a IA nao retornar miniaturas suficientes, o sistema complementa com deteccao nativa do PDF.
- Em ultimo caso, usa fallback heuristico para nao interromper a geracao.
