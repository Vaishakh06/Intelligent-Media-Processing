# Intelligent Media Processing Pipeline

## Architecture Overview

This project is an asynchronous image processing pipeline for vehicle images.
It accepts image uploads, stores them securely, processes them in the background,
and returns structured analysis results through APIs.

### Components
- **API (FastAPI)**: Upload, status, and results endpoints.
- **Worker (RQ + Redis)**: Background image analysis jobs.
- **Database (Supabase PostgreSQL)**: Job metadata and analysis results.
- **Storage (Supabase Storage)**: Private image storage with signed URLs.
- **Queue (Redis)**: Durable job queue for the RQ worker.

### Analysis Checks
1. Blur detection (Laplacian variance)
2. Brightness / low-light detection
3. Image dimensions and format validation
4. OCR extraction (Tesseract)
5. Indian vehicle registration number validation
6. Exact duplicate detection (SHA-256)
7. Visually similar duplicate detection (perceptual hashing)

## Setup

### Local Development

1. Clone the repository and navigate to `intelligent-media-pipeline/`.
2. Copy `.env.example` to `.env` and fill in your Supabase credentials.
3. Start local services:

```bash
docker-compose up -d
```

4. Run database migrations:

```bash
alembic upgrade head
```

5. Start the API:

```bash
uvicorn app.main:app --reload
```

6. Start the worker (separate terminal):

```bash
rq worker --url redis://localhost:6379/0
```

## API Endpoints

- `POST /api/upload` — Upload a vehicle image
- `GET /api/status/{processing_id}` — Check processing status
- `GET /api/results/{processing_id}` — Get analysis results
- `GET /api/health` — Health check

## Testing

```bash
pytest
```

## Deployment

Deploy the API and worker as separate services on Railway (or similar),
connecting to Supabase and Redis. See README for full deployment guide.

## AI Usage Disclosure

AI tools were used to assist in generating code, architecture recommendations,
and documentation. All code was reviewed and validated by the developer.

## Limitations

- Heuristic image checks do not conclusively prove tampering or authenticity.
- OCR accuracy depends on image quality and plate angle.
- Free-tier hosting may hibernate idle services.
