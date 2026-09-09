from mdtpdb.catalog.metadata import *
from datetime import datetime
import uuid

class SQLSession:

    def __init__(self):
        self.session_id = str(uuid.uuid4())
        self.current_db = "db"
        self.default_catalog = "public"
        self.started_at = datetime.now()

    def set_current_db(self, db_name):
        self.current_db = db_name
