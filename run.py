import os

from app import create_app, db
from app.config.settings import Config

app = create_app()

if __name__ == '__main__':
    app.run(
        host=getattr(Config, 'HOST', os.getenv('HOST', '0.0.0.0')),
        port=int(os.getenv('PORT', getattr(Config, 'PORT', 3050))),
        debug=os.getenv('FLASK_DEBUG', str(getattr(Config, 'FLASK_DEBUG', False))).lower() == 'true',
    )
