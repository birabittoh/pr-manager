import json
from datetime import datetime
from pathlib import Path

from modules import config

from peewee import SqliteDatabase, Model, CharField, IntegerField, BooleanField, DateTimeField

db_path = str(config.DATABASE_PATH)
db = SqliteDatabase(db_path)

class BaseModel(Model):
    class Meta:
        database = db

class Publication(BaseModel):
    name = CharField(unique=True)
    display_name = CharField(null=True)
    issue_id = CharField()
    max_scale = IntegerField()
    language = CharField()
    enabled = BooleanField(default=True)
    last_finished = CharField(null=True)
    created_at = DateTimeField(default=datetime.now)

class FileWorkflow(BaseModel):
    publication_name = CharField()
    key = CharField()
    downloaded = BooleanField(default=False)
    ocr_processed = BooleanField(default=False)
    uploaded = BooleanField(default=False)
    # Paused workflows are kept in the DB (so the scheduler doesn't recreate them) but not downloaded.
    paused = BooleanField(default=False)
    channel_id = IntegerField(null=True)
    message_id = IntegerField(null=True)
    created_at = DateTimeField(default=datetime.now)
    updated_at = DateTimeField(default=datetime.now)
    
    class Meta:
        indexes = (
            (('publication_name', 'key'), True),
        )

class Setting(BaseModel):
    """Runtime-editable setting (key/value). Managed through modules.settings."""
    key = CharField(primary_key=True)
    value = CharField(null=True)
    updated_at = DateTimeField(default=datetime.now)

class MlolCredential(BaseModel):
    """MLOL library card. Tried in ascending `position`; skipped once `invalid`."""
    website = CharField()
    username = CharField()
    password = CharField()
    position = IntegerField(default=0)
    invalid = BooleanField(default=False)
    invalid_reason = CharField(null=True)
    invalidated_at = DateTimeField(null=True)
    last_success_at = DateTimeField(null=True)
    created_at = DateTimeField(default=datetime.now)

def init_db():
    db.connect()
    db.create_tables([Publication, FileWorkflow, Setting, MlolCredential])
    if 'paused' not in [c.name for c in db.get_columns('fileworkflow')]:
        db.execute_sql('ALTER TABLE fileworkflow ADD COLUMN paused INTEGER NOT NULL DEFAULT 0')
    
    input_file = Path(__file__).parent.parent / "input.json"
    if input_file.exists():
        with open(input_file, 'r') as f:
            publications = json.load(f)
            for pub in publications:
                Publication.get_or_create(
                    name=pub['name'],
                    defaults={
                        'issue_id': pub['issue_id'],
                        'max_scale': pub['max_scale'],
                        'language': pub['language'],
                        'display_name': pub.get('display_name', None)
                    }
                )
    db.close()
