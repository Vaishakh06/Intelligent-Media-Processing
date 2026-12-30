# Intelligent Media Processing Pipeline

## Architecture Overview

This project is an asynchronous image processing pipeline for vehicle images.
It accepts image uploads, stores them securely, processes them in the background,
and returns structured analysis results through APIs.

### Components

| Component | Technology | Purpose |
|-----------|-----------|---------|
| API | FastAPI (Python) | Upload, status, results endpoints |
| Worker | RQ + Redis (Python) | Background image analysis jobs |
| Database | Supabase PostgreSQL | Job metadata and analysis results |
| Storage | Supabase Storage (private bucket) | Secure storage of uploaded vehicle images |
| Queue | Redis | Durable job queue for RQ worker |

### Analysis Checks (7 checks)

1. **Blur detection** — Laplacian variance via OpenCV
2. **Brightness / low-light detection** — Mean grayscale intensity via OpenCV
3. **Image dimensions & format validation** — Pillow size/format check
4. **OCR extraction** — Tesseract OCR with alphanumeric whitelist
5. **Indian vehicle registration validation** — Regex against `AA DD AA DDDD` format
6. **Exact duplicate detection** — SHA-256 hash comparison
7. **Visually similar duplicate detection** — Perceptual hashing (imagehash)

**Important:** All checks are heuristic. None conclusively prove image tampering,
authenticity, or vehicle registration validity. See "Limitations" below.

## Folder Structure

```
intelligent-media-pipeline/
├── app/
│   ├── __init__.py
│   ├── main.py              # FastAPI app entry point
│   ├── config.py            # Pydantic settings (env vars)
│   ├── api/
│   │   ├── __init__.py
│   │   ├── dependencies.py  # DB/storage dependencies
│   │   ├── routes.py        # Upload, status, results endpoints
│   │   └── schemas.py       # Pydantic response schemas
│   ├── core/
│   │   ├── __init__.py
│   │   └── storage.py       # Supabase Storage client
│   ├── db/
│   │   ├── __init__.py
│   │   ├── database.py      # DB connection/session
│   │   └── models.py        # SQLAlchemy models
│   ├── jobs/
│   │   ├── __init__.py
│   │   ├── rq_queue.py         # RQ queue management + recovery
│   │   ├── tasks.py            # Background processing task
│   │   └── worker.py           # Worker entrypoint
│   ├── analysis/
│   │   ├── __init__.py
│   │   └── checks.py           # 7 image analysis checks
│   └── models/
│       └── __init__.py
├── alembic/
│   ├── env.py
│   └── versions/
│       ├── 0001_initial.py
│       └── 0002_add_rq_job_id.py
├── tests/
│   ├── __init__.py
│   ├── test_phase2_migration.py
│   ├── test_phase2_models.py
│   ├── test_phase3_upload.py
│   ├── test_phase4_queue.py
│   ├── test_phase5_analysis.py
│   └── test_phase6_apis.py
├── .env.example             # Environment variable template
├── .gitignore
├── Dockerfile               # Container image (Tesseract + OpenCV)
├── docker-compose.yml       # Local development services
├── requirements.txt         # Python dependencies
├── start.sh                 # Production entrypoint (FastAPI + RQ worker)
├── sample1.json             # Sample image 1 API response
├── sample2.json             # Sample image 2 API response
├── sample3.json             # Sample image 3 API response
├── duplicate.json           # Exact duplicate image API response
├── sample1_results.png      # Sample image 1 results screenshot
├── sample2_results.png      # Sample image 2 results screenshot
├── sample3_results.png      # Sample image 3 results screenshot
├── duplicate_results.png    # Exact duplicate detection results screenshot
└── README.md
```

## Database Schema

### `processing_jobs`
| Column | Type | Description |
|--------|------|-------------|
| id | UUID PK | processing_id returned to client |
| original_filename | TEXT | Uploaded filename |
| storage_path | TEXT | Supabase Storage private path |
| file_size | INT | File size in bytes |
| mime_type | VARCHAR | Verified MIME type |
| sha256 | TEXT | Exact-duplicate hash (indexed) |
| rq_job_id | VARCHAR | RQ job ID (indexed) |
| status | VARCHAR | pending / processing / completed / failed |
| retry_count | INT | Number of retry attempts |
| max_retries | INT | Maximum retries (default 3) |
| retry_delay_seconds | INT | Base retry delay in seconds |
| next_retry_at | TIMESTAMP | Next scheduled retry time |
| started_at | TIMESTAMP | When worker picked up job |
| completed_at | TIMESTAMP | When job finished |
| failed_at | TIMESTAMP | When job permanently failed |
| error_message | TEXT | Failure reason |
| last_heartbeat_at | TIMESTAMP | Worker liveness heartbeat |
| created_at | TIMESTAMP | Job creation time |

### `analysis_results`
| Column | Type | Description |
|--------|------|-------------|
| id | UUID PK | Result ID |
| job_id | UUID FK | Reference to processing_jobs |
| check_name | VARCHAR | blur, brightness, dimensions, ocr, plate_validation, duplicate_exact, duplicate_similar |
| check_result | JSONB | Structured check output |
| confidence | FLOAT | Confidence score (0-1) |
| created_at | TIMESTAMP | Result creation time |

### `duplicate_relationships`
| Column | Type | Description |
|--------|------|-------------|
| id | UUID PK | Relationship ID |
| job_id | UUID FK | Source job |
| duplicate_job_id | UUID FK | Duplicate target job |
| duplicate_type | VARCHAR | 'exact' or 'similar' |
| similarity_score | FLOAT | Similarity score (0-1) |
| created_at | TIMESTAMP | Relationship creation time |

## API Endpoints

### POST `/api/upload`
Upload a vehicle image for asynchronous processing.

**Request:** `multipart/form-data` with `file` field

**Response (202):**
```json
{
  "processing_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "pending",
  "message": "Image uploaded successfully. Processing queued.",
  "duplicate_of": null
}
```

**Duplicate response:**
```json
{
  "processing_id": "660e8400-e29b-41d4-a716-446655440000",
  "status": "completed",
  "message": "Exact duplicate detected. Existing analysis results reused.",
  "duplicate_of": "550e8400-e29b-41d4-a716-446655440000"
}
```

**Errors:**
- `400` — Invalid format, empty file, invalid UUID
- `413` — File exceeds 10 MB limit
- `502` — Storage upload failure
- `500` — Database failure

### GET `/api/status/{processing_id}`
Check processing status.

**Response (200):**
```json
{
  "processing_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "completed",
  "created_at": "2026-12-29T10:00:00Z",
  "started_at": "2026-12-29T10:00:05Z",
  "completed_at": "2026-12-29T10:00:10Z",
  "failed_at": null,
  "retry_count": 0,
  "max_retries": 3,
  "error_message": null,
  "next_retry_at": null
}
```

### GET `/api/results/{processing_id}`
Get structured analysis results.

**Response (200, completed job):**
```json
{
  "processing_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "completed",
  "checks": {
    "blur": {
      "check_name": "blur",
      "outcome": "sharp",
      "score": 150.5,
      "confidence": 0.85,
      "details": {
        "method": "Laplacian variance",
        "threshold": 100.0,
        "limitation": "Cannot distinguish motion blur from defocus blur"
      }
    },
    "plate_validation": {
      "check_name": "plate_validation",
      "outcome": "valid_format",
      "score": null,
      "confidence": 0.8,
      "details": {
        "extracted_text": "MH12DE1234",
        "cleaned_text": "MH12DE1234",
        "pattern": "AA DD AA DDDD",
        "strict_match": true,
        "ocr_confidence": 0.9,
        "limitation": "Format validation only. Does NOT prove registration authenticity."
      }
    }
  },
  "summary": {
    "message": "Analysis completed",
    "total_checks": 7,
    "completed_checks": 7,
    "failed_checks": 0
  }
}
```

**Duplicate exact result** — when the uploaded image is a byte-for-byte duplicate of a previous upload, the `duplicate_exact` check returns:

```json
{
  "check_name": "duplicate_exact",
  "outcome": "exact_duplicate",
  "score": null,
  "confidence": 1,
  "details": {
    "method": "SHA-256 hash comparison",
    "hash": "2234aeabbe35f99d8eed39ad05cbb7f77ac483fdf47ea1697cb4ad8b711b0484",
    "compared_against": 0,
    "is_duplicate": true,
    "duplicate_of": "d11f4464-6e77-45a4-971c-3ab0cedc36e2"
  }
}
```

**Response (200, pending/processing/failed job):**
```json
{
  "processing_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "pending",
  "checks": {},
  "summary": {
    "message": "Job is pending. Results not yet available.",
    "total_checks": 0,
    "completed_checks": 0
  }
}
```

**Errors:**
- `404` — Job not found
- `400` — Invalid UUID format

### GET `/api/health`
Health check. Returns `{"status": "ok"}`.
### Interactive API Docs

Visit `https://intelligent-media-processing-6ks5.onrender.com/docs` for Swagger UI.

### Live Application

The application is deployed on Render Free Tier:

- **API base URL**: `https://intelligent-media-processing-6ks5.onrender.com`
- **Health check**: `https://intelligent-media-processing-6ks5.onrender.com/api/health`
- **Swagger UI**: `https://intelligent-media-processing-6ks5.onrender.com/docs`

## Setup

### Local Development

1. Clone the repository and navigate to `intelligent-media-pipeline/`.
2. Copy `.env.example` to `.env` and fill in your Supabase credentials:

```bash
cp .env.example .env
```

3. Edit `.env` with your Supabase URL, service role key, Upstash Redis URL, and other settings before running the application.
4. Start supporting services (Redis and PostgreSQL) using Docker Compose:

```bash
docker-compose up -d
```

5. Run database migrations:

```bash
alembic upgrade head
```

6. Start the FastAPI server:

```bash
uvicorn app.main:app --reload
```

7. Start the RQ worker (in a separate terminal):

```bash
python app/jobs/worker.py
```

8. Access the API at `http://localhost:8000`.

### Testing

```bash
pytest
```

### Deployment (Render Free Tier + Supabase + Upstash Redis)

This application is designed to deploy on **Render's free tier** with **Supabase** (free tier) for database and storage, and **Upstash Redis** (free tier) for the job queue.

#### Prerequisites

1. **GitHub account** — Create a repository and push this code
2. **Supabase account** — Create a project at https://supabase.com
3. **Render account** — Create an account at https://render.com
4. **Upstash account** — Create an account at https://upstash.com

#### Step 1: Supabase Setup

1. Create a new Supabase project
2. Go to **Settings → Database** and copy the connection string (PostgreSQL)
3. Go to **Settings → API** and copy the project URL and `service_role` key
4. Go to **Storage** and create a private bucket named `vehicle-images`

#### Step 2: Upstash Redis Setup

1. Create a new Redis database at https://console.upstash.com
2. Choose the **free tier** (up to 10,000 commands/day)
3. Copy the **TLS connection URL** (starts with `rediss://`)
4. Note: Upstash Redis requires TLS — use the `rediss://` URL as `REDIS_URL`

#### Step 3: Render Setup

1. Create a new **Web Service** on Render and connect your GitHub repository
2. Render will auto-detect the `Dockerfile` — select "Docker" as the deployment method
3. Configure the service:
   - **Runtime**: Docker
   - **Start command**: `./start.sh` (defined in Dockerfile CMD)
   - **Health check path**: `/api/health`
   - **Instance type**: Free (512 MB RAM)
4. Add environment variables in the Render dashboard (see table below)

#### Step 4: Environment Variables

Set these in the Render dashboard:

| Variable | Description | Example |
|----------|-------------|---------|
| `DATABASE_URL` | Supabase PostgreSQL connection string | `postgresql://postgres:xxx@db.xxx.supabase.co:5432/postgres` |
| `SUPABASE_URL` | Supabase project URL | `https://xxx.supabase.co` |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase service role key | `eyJ...` |
| `SUPABASE_STORAGE_BUCKET` | Storage bucket name | `vehicle-images` |
| `REDIS_URL` | Upstash Redis TLS URL | `rediss://default:xxx@xxx.upstash.io:6379` |
| `MAX_FILE_SIZE_MB` | Max upload size in MB | `10` |
| `ALLOWED_MIME_TYPES` | Allowed MIME types | `["image/jpeg","image/png","image/webp"]` |
| `MAX_RETRIES` | Maximum retry attempts | `3` |
| `RETRY_DELAY_SECONDS` | Base retry delay in seconds | `60` |
| `STUCK_JOB_TIMEOUT_MINUTES` | Stuck job recovery timeout | `10` |

**Never commit secrets to git.** Use `.env` for local development and Render's dashboard for production.

#### Step 5: Database Migrations

Run migrations on the deployed Supabase database:

```bash
DATABASE_URL=<your-supabase-url> alembic upgrade head
```

Or connect to Render and run:

```bash
# Render doesn't have a direct CLI for one-off commands in free tier
# Run locally against Supabase before deploying:
DATABASE_URL=<your-supabase-url> alembic upgrade head
```

## Testing Results

| Metric | Count |
|--------|-------|
| Total tests | 107 |
| Passed | 107 |
| Failed | 0 |
| Skipped | 1 (OCR integration — Tesseract binary not installed in host test environment) |

### Live Testing Results

The deployed application was tested with four images: three unique vehicle images and one exact duplicate.

| Image | Upload | Processing Status | Analysis Checks | Failed Checks |
|-------|--------|-------------------|-----------------|---------------|
| Sample 1 | Success | Completed | 7/7 | 0 |
| Sample 2 | Success | Completed | 7/7 | 0 |
| Sample 3 | Success | Completed | 7/7 | 0 |
| Duplicate | Success | Completed | 7/7 | 0 |

All three unique images completed all seven analysis checks with zero failed checks. OCR returned `no_text` for these samples (no number plate text detected in the test images); this does not indicate a failure of the OCR system.

Duplicate handling was also tested:
- Exact duplicate detection correctly identified a previously uploaded image (SHA-256 hash match).
- Duplicate processing was avoided (no redundant analysis).
- `GET /api/results/{processing_id}` correctly returned all seven original analysis results for the duplicate job, with the `duplicate_exact` check showing `outcome: exact_duplicate`, `is_duplicate: true`, and `duplicate_of` pointing to the original job's processing ID.

Docker build and startup verified successfully. Memory usage ~96.52 MiB (well within Render's 512 MB free-tier limit). Tesseract, OpenCV, PIL, imagehash, and pytesseract confirmed working inside the container.

### Docker Compose Verification

All four services in `docker-compose.yml` were started successfully:

| Service | Container | Status |
|---------|-----------|--------|
| API | `intelligent-media-pipeline-api-1` | Started; `/api/health` returned `{"status":"ok"}` |
| Worker | `intelligent-media-pipeline-worker-1` | Started; connected to Redis and listening on default queue |
| Redis | `intelligent-media-pipeline-redis-1` | Started; `redis-cli ping` returned `PONG` |
| PostgreSQL | `intelligent-media-pipeline-db-1` | Started; `pg_isready` confirmed accepting connections |

All services communicated correctly within the Docker network. RQ worker subscribed to the default queue and processed jobs. FastAPI health endpoint responded successfully.

### Seed Scripts

No separate database seed script is currently implemented; test data is supplied through API uploads.

## Live Testing Screenshots

Screenshots of the deployed application's results for the three sample images and the duplicate detection test:

| Image | Screenshot |
|-------|-----------|
| Sample 1 | ![Sample 1 results](sample1_results.png) |
| Sample 2 | ![Sample 2 results](sample2_results.png) |
| Sample 3 | ![Sample 3 results](sample3_results.png) |
| Duplicate | ![Duplicate detection results](duplicate_results.png) |

## Test Cases

Four test images were used for end-to-end validation:

| Image | Description |
|-------|-------------|
| Sample 1 | Unique vehicle image |
| Sample 2 | Unique vehicle image |
| Sample 3 | Unique vehicle image |
| Duplicate | Exact byte-for-byte duplicate of Sample 1 |

Each image was uploaded through the API, processed asynchronously by the worker, and all seven analysis checks were executed successfully. The duplicate image was correctly identified via SHA-256 hash matching, and its results endpoint returned the original job's analysis results.

## AI Usage Disclosure

AI tools were used to assist in generating code, architecture recommendations,
documentation, and test cases. AI was used to suggest code structures, propose
error-handling logic, and draft test cases. AI-generated code was not accepted
blindly; it was reviewed, validated against actual library behavior and runtime
behavior, and corrected where necessary.

Specific examples of AI-generated suggestions that required correction during
development and validation:

- **RQ retry handling:** An initial approach relied on the RQ `Job.retry_count`
  attribute, but the installed RQ version does not expose that attribute.
  Retry counting was corrected to use a database-tracked `retry_count` field on
  the `processing_jobs` table instead.
- **Database connection handling:** Initial database connection setup created a
  new SQLAlchemy engine on every request, exhausting Supabase connection limits
  under concurrent access. Engine caching with a single shared connection pool
  (`pool_size=3`, `max_overflow=0`) and retry-aware error handling were added
  after observing `EMAXCONNSESSION` and SSL `EOF` errors.
- **OCR performance:** The initial OCR implementation made multiple Tesseract
  calls per image and caused timeouts. It was optimized to a single Tesseract
  `psm 7` invocation with a 30-second timeout, image upscaling (2x), and
  contrast enhancement.

These issues were identified through actual testing and debugging. Not every
issue was caused by AI-generated code; some arose from understanding the actual
library behavior during development. The final implementation was validated
through `pytest` (107 passed, 1 skipped, 0 failed), Docker image builds,
Docker Compose integration testing, and live API testing against the deployed
application.

## Assumptions and Trade-offs

### Assumptions
- Indian vehicle registration plates follow `AA DD AA DDDD` format (e.g., MH12DE1234)
- OCR accuracy depends on image quality, plate angle, resolution, and lighting
- Free-tier hosting services may sleep after inactivity
- Users have access to Supabase and Upstash accounts

### Trade-offs
- **Supabase Storage + PostgreSQL** instead of separate S3 + EC2: Simplifies infrastructure, single provider
- **Redis + RQ** instead of Celery/Kafka: Lightweight, Python-native, easy to deploy on free tier
- **Tesseract OCR** instead of EasyOCR/cloud OCR: No API keys, free, lighter weight; lower accuracy on angled plates
- **OpenCV + Pillow** instead of ML models: No model downloads, fast inference; heuristic only, no tampering proof
- **Render free tier**: 512 MB RAM, spins down after 15 min idle, wakes on request; acceptable for demo
- **Upstash Redis free tier**: TLS required (`rediss://` URL), 10,000 commands/day limit
- **Scalability**: The current deployment is suitable for demonstration and low-volume processing. A single Render container has limited CPU and memory. Higher workloads would require independently scalable API and worker services, bounded database queries, monitoring, and production-grade infrastructure.

## Limitations

- Heuristic image checks do NOT conclusively prove tampering or authenticity
- Plate validation checks format only, NOT registration authenticity
- OCR accuracy depends on image quality and plate angle
- Perceptual hashing may miss resized or heavily re-compressed duplicates
- Render Free Tier may sleep after inactivity, causing a cold-start delay on the first request
- Tesseract OCR binary not available in test environment (integration test skipped)

## Future Improvements

- **Improve Number Plate Recognition:** Enhance OCR accuracy for vehicle number plates, especially in images with low resolution, poor lighting, blur, unusual angles, or unclear characters. Future improvements could include a dedicated license plate detection model, improved image preprocessing techniques, and a more robust OCR engine.
- Add support for additional vehicle registration formats beyond Indian plates
- Add image pre-processing options (deskewing, contrast adjustment) as configurable options
- Add rate limiting and authentication to the API endpoints
- Add metrics and monitoring (e.g., Prometheus metrics endpoint) for production observability