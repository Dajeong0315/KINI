"""Serve the public LG_KINI catalog's WebP images at their existing URLs."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import re

from flask import Blueprint, current_app, send_file
from psycopg import Error as PostgresError

from .lg_kini_repository import enabled
from .postgres_repository import connect_postgres


ingredient_images = Blueprint('ingredient_images', __name__)
WEBP_FILENAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*\.webp')


@ingredient_images.get('/static/images/ingredients/<filename>')
def image(filename):
    static_path = f'images/ingredients/{filename}'
    if enabled() and WEBP_FILENAME.fullmatch(filename):
        try:
            with closing(connect_postgres()) as db:
                row = db.execute('''
                    SELECT image_bytes FROM public.ingredients
                    WHERE image_url=? AND image_bytes IS NOT NULL
                    ORDER BY id LIMIT 1
                ''', (f'/static/{static_path}',)).fetchone()
        except (PostgresError, RuntimeError):
            current_app.logger.warning('Catalog image lookup failed; using the packaged asset')
        else:
            if row and row['image_bytes']:
                data = bytes(row['image_bytes'])
                return send_file(BytesIO(data), mimetype='image/webp',
                                 etag=sha256(data).hexdigest())
    return current_app.send_static_file(static_path)
