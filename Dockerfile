# pull 'python' image
FROM python:3.13-slim-trixie

# copy app to image's '/app'
WORKDIR /app
COPY . .

# pull 'requirements.txt' dependencies (system site-packages of the image; no venv needed)
RUN pip install --no-cache-dir -r requirements.txt

# expose '8000' port
EXPOSE 8000
VOLUME ["/app/data/"]

# run 'lacznik'
ENTRYPOINT [ "python3", "-m", "lacznik" ]
CMD [ "serve" ]
