from flask import Flask

from .admin import register_admin_routes
from .routes import register_routes


def create_app():
    app = Flask(__name__)
    register_admin_routes(app)
    register_routes(app)
    return app


app = create_app()
