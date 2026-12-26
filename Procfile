web: flask --app run db upgrade && flask --app run seed-db && gunicorn --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120 run:app
