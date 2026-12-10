"""Serve the public LG_KINI catalog's WebP images at their existing URLs."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re

from flask import Blueprint, abort, current_app, send_file, send_from_directory
from psycopg import Error as PostgresError

from .lg_kini_repository import enabled
from .postgres_repository import connect_postgres


ingredient_images = Blueprint('ingredient_images', __name__)
WEBP_FILENAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*\.webp')
CATALOG_IMAGE_PREFIX = '/static/images/ingredients/'
THUMBNAIL_PREFIX = '/static/images/ingredient-thumbnails/'


def ingredient_thumbnail_url(image_url):
    if isinstance(image_url, str) and image_url.startswith(CATALOG_IMAGE_PREFIX):
        filename = image_url.removeprefix(CATALOG_IMAGE_PREFIX)
        if WEBP_FILENAME.fullmatch(filename):
            return THUMBNAIL_PREFIX + filename
    return None


@ingredient_images.get(THUMBNAIL_PREFIX + '<filename>')
def packaged_thumbnail(filename):
    if not WEBP_FILENAME.fullmatch(filename):
        abort(404)
    return send_from_directory(current_app.static_folder, f'images/ingredients/{filename}',
                               mimetype='image/webp', max_age=86400)


@ingredient_images.get('/static/images/ingredients/<filename>')
def image(filename):
    static_path = f'images/ingredients/{filename}'
    if enabled() and WEBP_FILENAME.fullmatch(filename):
        try:
            packaged = (Path(current_app.static_folder) / static_path).read_bytes()
        except OSError:
            packaged = None
        packaged_hash = sha256(packaged).digest() if packaged is not None else None
        try:
            with closing(connect_postgres()) as db:
                # A matching file can be served locally. A changed or new
                # catalog photo still comes from the database in the same read.
                row = db.execute('''
                    SELECT CASE WHEN pg_catalog.sha256(image_bytes)=?::bytea
                                THEN NULL ELSE image_bytes END AS image_bytes
                    FROM public.ingredients WHERE image_url=? AND image_bytes IS NOT NULL
                    ORDER BY id LIMIT 1
                ''', (packaged_hash, f'/static/{static_path}')).fetchone()
        except (PostgresError, RuntimeError):
            current_app.logger.warning('Catalog image lookup failed; using the packaged asset')
        else:
            if row:
                received = row['image_bytes']
                data = packaged if received is None else bytes(received)
                if data:
                    digest = packaged_hash if received is None else sha256(data).digest()
                    return send_file(BytesIO(data), mimetype='image/webp',
                                     etag=digest.hex())
    return current_app.send_static_file(static_path)
