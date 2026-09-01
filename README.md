# r/progmetal Album Catalog

Django web application for browsing and visualizing progressive metal album releases from r/progmetal's community-maintained spreadsheet.

## Features

- Browse album releases with cover art, metadata, and filtering
- Daily synchronization from Google Sheets
- Album metadata enriched via Spotify API
- Filter by genre and vocal style
- Responsive tile-based interface

## Data Sources

- **Google Sheets**: Community release tracker (2,147+ albums)
  - Edit view: https://docs.google.com/spreadsheets/d/1fQFg52uaojpRCz29EzSHVpsX5SYVJ2VN8IuKs9XA5W8/edit?gid=1232942063#gid=1232942063
  - XLSX export (preserves Spotify hyperlinks): `?format=xlsx&gid=803985331`
- **Spotify Web API**: Album metadata (cover art, release dates, etc.)

## Setup

### Option 1: Docker Setup (Recommended)

Docker provides PostgreSQL database and isolated environment:

1. **Prerequisites**: Install [Docker](https://docs.docker.com/get-docker/) and [Docker Compose](https://docs.docker.com/compose/install/)

2. **Configure environment**:
   ```bash
   cp .env.example .env
   # Edit .env and add your Spotify API credentials
   # (DATABASE_URL is already configured for Docker in docker-compose.yml)
   ```

3. **Start services**:
   ```bash
   # Start PostgreSQL and Django
   make up

   # Run migrations
   make migrate

   # Import test data
   make import
   ```

4. **Access application**: http://localhost:8000

5. **Useful commands**:
   ```bash
   make logs        # View all logs
   make shell       # Django shell
   make test        # Run tests
   make down        # Stop services
   make help        # See all commands
   ```

### Option 2: Local Development (SQLite)

For quick local development without Docker:

1. **Install dependencies**:
   ```bash
   uv sync
   ```

2. **Configure environment variables**:
   ```bash
   cp .env.example .env
   # Edit .env and add your Spotify credentials
   # Leave DATABASE_URL empty to use SQLite
   ```

3. **Run migrations**:
   ```bash
   python manage.py migrate
   ```

4. **Import albums**:
   ```bash
   # Test with first 3 albums
   python manage.py import_albums --limit 3

   # Import all 2,500+ albums (takes ~10 minutes due to Spotify API rate limits)
   python manage.py import_albums
   ```

5. **Start development server**:
   ```bash
   python manage.py runserver
   ```

## PostgreSQL Connection Details

When using Docker (via `make up`):
- **Host**: localhost
- **Port**: 5432
- **Database**: progmetal
- **User**: progmetal
- **Password**: progmetal_dev_password
- **Connection String**: `postgresql://progmetal:progmetal_dev_password@localhost:5432/progmetal`

## Running Tests

```bash
# Run all tests
python -m pytest tests/ -v

# Run specific test file
python -m pytest tests/test_google_sheets_service.py -v

# Run with coverage
python -m pytest tests/ --cov=catalog --cov-report=html
```

## Synology DSM Deployment

You can run the app as a standalone container on a Synology NAS using DSM Container Manager.

### 1. Build and export the image

```bash
make export-image
```

This produces `progmetal-web.txz` in the project root.

### 2. Import the image into DSM

In DSM Container Manager go to **Image → Add → Import From File** and select `progmetal-web.txz`.

### 3. Set up PostgreSQL

Create a PostgreSQL container first (or use an existing one). Note its host IP/hostname, port, database name, user, and password — you'll need these below.

### 4. Create the container

Create a new container from the imported image and set the following environment variables:

| Variable | Description | Example |
|---|---|---|
| `DATABASE_URL` | Full PostgreSQL connection string | `postgresql://user:pass@192.168.1.10:5432/progmetal` |
| `DB_HOST` | PostgreSQL host (used for startup readiness check) | `192.168.1.10` |
| `DB_USER` | PostgreSQL user (used for startup readiness check) | `progmetal` |
| `DB_PORT` | PostgreSQL port (optional, defaults to `5432`) | `5432` |
| `ALLOWED_HOSTS` | Comma-separated list of hostnames/IPs the app is served from | `192.168.1.10,my-nas.local` |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated origins (scheme+host) allowed to make POST requests | `http://192.168.1.10:8000,http://my-nas.local:8000` |
| `DJANGO_SETTINGS_MODULE` | Django settings module | `config.settings` |
| `SPOTIFY_CLIENT_ID` | Spotify API client ID | `abc123...` |
| `SPOTIFY_CLIENT_SECRET` | Spotify API client secret | `xyz789...` |

Map container port `8000` to whatever host port you want (e.g. `8080 → 8000`).

### 5. First boot

On the first start the container will automatically:
1. Wait until PostgreSQL is accepting connections
2. Run `migrate` to create all database tables
3. Start the Django server

No manual migration step is needed. Subsequent restarts are safe — `migrate` is idempotent.

### 6. Import data

Once the container is running, open a shell in DSM Container Manager (or `docker exec`) and run:

```bash
python manage.py import_albums
```

## Architecture

- **Django 5.2.8** with Python 3.14
- **PostgreSQL** (production) / **SQLite** (development)
- **HTMX** for dynamic filtering without full page reloads
- **Spotify API** via spotipy library
- **openpyxl** for parsing XLSX exports (preserves hyperlinks)
