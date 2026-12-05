# pull 'python' image
FROM python:3.13-slim-trixie

# copy app to image's '/app'
WORKDIR /app
COPY . . 

# pull 'requirements.txt' dependencies
RUN python3 -m venv venv && pip install -r requirements.txt

# expose '8000' port
EXPOSE 8000
VOLUME ["/app/data/"]

# prepare 'lacznik'
RUN python3 -m lacznik setup
RUN python3 -m lacznik install-acp

# run 'lacznik'
ENTRYPOINT [ "sh", "-c", "python3 -m lacznik serve" ]
