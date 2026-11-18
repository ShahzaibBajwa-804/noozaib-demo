"""
Entry point for LOCAL DEVELOPMENT ONLY.

    python run.py

This uses Flask's built-in development server, which is not hardened for
production traffic. For production, use `wsgi.py` with a real WSGI server
(see README / .env.example) — never this file.

Debug mode is driven entirely by FLASK_ENV: it is only ever on when
FLASK_ENV=development (the default for local use), so an unset or
production FLASK_ENV can never accidentally leave debug on.
"""

from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(debug=app.config["DEBUG"], host="0.0.0.0", port=5000)
