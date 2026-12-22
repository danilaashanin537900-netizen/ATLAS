FROM python:3.12-slim
WORKDIR /report
COPY --chmod=0444 dist/index.html .
USER 65534:65534
CMD ["python","-m","http.server","3000","--bind","0.0.0.0"]
