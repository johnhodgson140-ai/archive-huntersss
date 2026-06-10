# Archive Hunter Website Package

This package creates a web application interface for Archive Hunter.

## What it includes

- `web.py` — Flask web application for searching archive fashion, recording memory notes, and creating hunts.
- `run_web.bat` — Windows launcher for the web app.
- `.env.example` — sample environment file.
- `requirements-web.txt` — Flask and web dependencies.
- `templates/index.html` — web UI template.
- `static/style.css` — website styling.

## To use it

1. Copy these files into your repository root.
2. Add `Flask>=2.3.0` to your main `requirements.txt` or install from `requirements-web.txt`.
3. Copy `.env.example` to `.env` and fill in your `ANTHROPIC_API_KEY`.
4. Run the web app with `run_web.bat`.
5. Open the site at `http://127.0.0.1:5000`.

## Notes

- This package uses the same AI intelligence as Archive Hunter but in a browser UI.
- It stores memory and hunt data locally if Supabase is not configured.
