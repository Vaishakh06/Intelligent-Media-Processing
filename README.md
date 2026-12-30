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
| Total tests | 96 |
| Passed | 96 |
| Failed | 0 |
| Skipped | 1 (OCR integration — Tesseract binary not installed in host test environment) |

### Live Testing Results

The deployed application was tested with three unique sample images:

| Image | Upload | Processing Status | Analysis Checks | Failed Checks |
|-------|--------|-------------------|-----------------|---------------|
| Sample 1 | Success | Completed | 7/7 | 0 |
| Sample 2 | Success | Completed | 7/7 | 0 |
| Sample 3 | Success | Completed | 7/7 | 0 |

All three images completed all seven analysis checks with zero failed checks. OCR returned `no_text` for these samples (no number plate text detected in the test images); this does not indicate a failure of the OCR system.

Duplicate handling was also tested:
- Exact duplicate detection correctly identified a previously uploaded image.
- Duplicate processing was avoided (no redundant analysis).
- `GET /api/results/{processing_id}` correctly returned all seven original analysis results for the duplicate job after the duplicate-results fix.

Docker build and startup verified successfully. Memory usage ~96.52 MiB (well within Render's 512 MB free-tier limit). Tesseract, OpenCV, PIL, imagehash, and pytesseract confirmed working inside the container.

## Live Testing Screenshots

Screenshots of the deployed application's results for the three sample images and the duplicate detection test are not yet included in the repository. Add the following files to `intelligent-media-pipeline/` to include them:

- `sample1_results.png` — Sample image 1 results.
- `sample2_results.png` — Sample image 2 results.
- `sample3_results.png` — Sample image 3 results.
- `duplicate_results.png` — Exact duplicate detection and reused results.

## AI Usage Disclosure

AI tools were used to assist in generating code, architecture recommendations,
documentation, and test cases. All code was reviewed, validated, and tested
by the developer before inclusion.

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

### Limitations
- Heuristic image checks do NOT conclusively prove tampering or authenticity
- Plate validation checks format only, NOT registration authenticity
- OCR accuracy depends on image quality and plate angle
- Perceptual hashing may miss resized or heavily re-compressed duplicates
- Render Free Tier may sleep after inactivity, causing a cold-start delay on the first request
- Tesseract OCR binary not available in test environment (integration test skipped)
