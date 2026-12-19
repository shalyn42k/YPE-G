FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ARG VOICE=0
WORKDIR /app
# ffmpeg — статическая сборка одним файлом (кадры из гифок/видео/кружков, пересохранение фото), закреплена по digest:
# пакет из Debian тянет ~450 МБ кодеков и графики, эта — ~135 МБ. Сборки есть для amd64 и arm64.
COPY --from=mwader/static-ffmpeg:7.1@sha256:a8090df5f5608daef387e1b2e93b98aaacb4d92153ad904e7d715c725724fca4 /ffmpeg /usr/local/bin/ffmpeg
COPY requirements.txt requirements-voice.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
 && if [ "$VOICE" = "1" ]; then pip install --no-cache-dir -r requirements-voice.txt; fi
COPY app app
COPY core core
COPY tools tools
COPY plugins plugins
# примеры персон — в образе (работает и без тома); compose монтирует ./personas поверх
COPY personas personas
CMD ["python", "-m", "app.main"]
