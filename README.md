# SportSphere

Django sports tournament and match management platform.

## Local setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

For local SQLite, set `DB_ENGINE=sqlite` before running Django.

## Environment variables

Do not commit real secrets. Set the values in PythonAnywhere's WSGI configuration or environment.

Required for production:

- `DJANGO_SECRET_KEY`
- `DJANGO_DEBUG=False`
- `ALLOWED_HOSTS`
- `CSRF_TRUSTED_ORIGINS`
- `DB_NAME`
- `DB_USER`
- `DB_PASSWORD`
- `DB_HOST`
- `EMAIL_HOST_USER`
- `EMAIL_HOST_PASSWORD`

Optional Razorpay variables:

- `RAZORPAY_KEY_ID`
- `RAZORPAY_KEY_SECRET`
- `RAZORPAY_WEBHOOK_SECRET`
- `REGISTRATION_PAYMENT_MODE`
