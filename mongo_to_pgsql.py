import logging
import sys
from pymongo.mongo_client import MongoClient
from pymongo.server_api import ServerApi
import psycopg2
from psycopg2.extras import execute_batch
from bson.decimal128 import Decimal128
from bson.objectid import ObjectId
from bson.timestamp import Timestamp
from bson.binary import Binary
from bson.regex import Regex
import json
import os
import re
import base64
import datetime

MEDIA_DIR = os.path.join(os.path.dirname(__file__), 'media')
os.makedirs(MEDIA_DIR, exist_ok=True)

# --- CONFIGURATION ---
# mongo connection info
# MONGO_URI = "mongodb+srv://usedev30:T4L39a7gXQtMGwCW@cluster0.bhgmzuc.mongodb.net/?retryWrites=true&w=majority&appName=Cluster0"
# MONGO_DB = "sample_mflix"  # TODO: set your database name

DB_CONNECTION='shopmool_laravel'
DB_HOST_SECONDARY='10.0.3.16'
# DB_HOST_SECONDARY=localhost
DB_PORT_SECONDARY=27017
DB_DATABASE_SECONDARY='shopmool_laravel'
MONGO_URI = "mongodb://" + DB_HOST_SECONDARY + ":" + str(DB_PORT_SECONDARY) + "/" + DB_DATABASE_SECONDARY + "?retryWrites=true&w=majority&appName=" + DB_CONNECTION
MONGO_DB = DB_DATABASE_SECONDARY
print(MONGO_URI)
# pg sql connection info
PG_CONN_INFO = {
    'dbname': 'mydb',   # TODO: set your PostgreSQL db
    'user': 'myuser',   # TODO: set your PostgreSQL user
    'password': 'mypassword', # TODO: set your PostgreSQL password
    'host': 'localhost',
    'port': 5432
}
BATCH_SIZE = 1000

# Migration mode: 'schema_only' or 'schema_data'
MIGRATION_MODE = 'schema_data'

# --- LOGGING SETUP ---
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger(__name__)

def connect_mongo():
    try:
        client = MongoClient(MONGO_URI, server_api=ServerApi('1'))
        client.admin.command('ping')
        logger.info("Connected to MongoDB.")
        return client
    except Exception as e:
        logger.error(f"MongoDB connection failed: {e}")
        raise Exception(f"MongoDB connection failed: {e}")

def connect_pgsql():
    try:
        conn = psycopg2.connect(**PG_CONN_INFO)
        logger.info("Connected to PostgreSQL.")
        return conn
    except Exception as e:
        logger.error(f"PostgreSQL connection failed: {e}")
        raise Exception(f"PostgreSQL connection failed: {e}")

def migrate_collection(mongo_db, pg_conn, collection_name, table_name):
    logger.info(f"Migrating collection '{collection_name}' to table '{table_name}'...")
    collection = mongo_db[collection_name]
    cursor = collection.find({})
    batch = []
    inserted = 0
    try:
        for doc in cursor:
            batch.append(doc)
            if len(batch) >= BATCH_SIZE:
                insert_batch(pg_conn, batch, table_name)
                inserted += len(batch)
                logger.info(f"Inserted {inserted} records so far.")
                batch = []
        if batch:
            insert_batch(pg_conn, batch, table_name)
            inserted += len(batch)
            logger.info(f"Inserted total {inserted} records.")
    except Exception as e:
        logger.error(f"Error migrating collection '{collection_name}': {e}")
    finally:
        cursor.close()

def insert_batch(pg_conn, batch, table_name):
    if not batch:
        return
    # Assumes all docs have the same keys
    keys = list(batch[0].keys())
    # Remove _id if present
    if '_id' in keys:
        keys.remove('_id')
    columns = ','.join(keys)
    placeholders = ','.join(['%s'] * len(keys))
    values = [[doc.get(k) for k in keys] for doc in batch]
    sql = f"INSERT INTO {table_name} ({columns}) VALUES ({placeholders})"
    try:
        with pg_conn.cursor() as cur:
            execute_batch(cur, sql, values)
        pg_conn.commit()
    except Exception as e:
        logger.error(f"Failed to insert batch: {e}")
        pg_conn.rollback()

import collections

def infer_pg_type(value):
    # Helper to determine if a value is a valid int
    def is_strict_int(val):
        try:
            if isinstance(val, bool):
                return False
            int(val)
            return True
        except Exception:
            return False
    # Helper to determine if a value is a valid float
    def is_strict_float(val):
        try:
            if isinstance(val, bool):
                return False
            float(val)
            return True
        except Exception:
            return False
    if isinstance(value, Decimal128):
        return 'DOUBLE PRECISION'
    if isinstance(value, bool):
        return 'BOOLEAN'
    elif isinstance(value, int):
        return 'BIGINT'
    elif isinstance(value, float):
        return 'DOUBLE PRECISION'
    elif isinstance(value, dict):
        return 'JSONB'
    elif isinstance(value, list):
        return 'JSONB'
    else:
        return 'TEXT'

def infer_schema(sample_docs):
    field_types = collections.defaultdict(set)
    field_values = collections.defaultdict(list)
    for doc in sample_docs:
        for k, v in doc.items():
            if k == '_id':
                continue
            field_types[k].add(infer_pg_type(v))
            field_values[k].append(v)
    schema = {}
    for k, types in field_types.items():
        values = field_values[k]
        # If all values are strictly int, use BIGINT
        if all(isinstance(v, int) and not isinstance(v, bool) for v in values if v is not None):
            schema[k] = 'BIGINT'
        # If all values are strictly float or int, use DOUBLE PRECISION
        elif all((isinstance(v, (int, float)) and not isinstance(v, bool)) or v is None for v in values):
            schema[k] = 'DOUBLE PRECISION'
        # If all values are bool or None, use BOOLEAN
        elif all(isinstance(v, bool) or v is None for v in values):
            schema[k] = 'BOOLEAN'
        # If all values are dict or None, use JSONB
        elif all(isinstance(v, dict) or v is None for v in values):
            schema[k] = 'JSONB'
        # If all values are list or None, use JSONB
        elif all(isinstance(v, list) or v is None for v in values):
            schema[k] = 'JSONB'
        # Otherwise, use TEXT (mixed types or strings)
        else:
            schema[k] = 'TEXT'
    return schema

def create_table_if_not_exists(pg_conn, table_name, schema):
    cols = []
    for k, t in schema.items():
        cols.append(f'"{k}" {t}')
    # Always include _id as TEXT PRIMARY KEY if present
    cols = ['_id TEXT PRIMARY KEY'] + cols
    colstr = ', '.join(cols)
    sql = f'CREATE TABLE IF NOT EXISTS "{table_name}" ({colstr});'
    try:
        with pg_conn.cursor() as cur:
            cur.execute(sql)
        pg_conn.commit()
        logger.info(f"Table '{table_name}' ensured in PostgreSQL.")
    except Exception as e:
        logger.error(f"Failed to create table '{table_name}': {e}")
        pg_conn.rollback()

def migrate_collection_auto(mongo_db, pg_conn, collection_name):
    logger.info(f"Migrating collection '{collection_name}'...")
    collection = mongo_db[collection_name]
    total_docs = collection.count_documents({})
    sample_size = max(2000, total_docs)
    sample_docs = list(collection.find().limit(sample_size))
    if not sample_docs:
        logger.info(f"Collection '{collection_name}' is empty. Skipping.")
        return
    
    # Always create the schema/table
    schema = infer_schema(sample_docs)
    create_table_if_not_exists(pg_conn, collection_name, schema)
    
    # Check migration mode - if schema_only, skip data migration
    if MIGRATION_MODE == 'schema_only':
        logger.info(f"Schema-only mode: Table '{collection_name}' created successfully. Skipping data migration.")
        return
    
    # Data migration (only if mode is 'schema_data')
    cursor = collection.find({})
    batch = []
    inserted = 0
    try:
        for doc in cursor:
            # Flatten _id
            doc = dict(doc)
            doc['_id'] = str(doc.get('_id'))
            batch.append(doc)
            if len(batch) >= BATCH_SIZE:
                insert_batch_auto(pg_conn, batch, collection_name, schema)
                inserted += len(batch)
                logger.info(f"Inserted {inserted} records so far in '{collection_name}'.")
                batch = []
        if batch:
            insert_batch_auto(pg_conn, batch, collection_name, schema)
            inserted += len(batch)
            logger.info(f"Inserted total {inserted} records in '{collection_name}'.")
    except Exception as e:
        logger.error(f"Error migrating collection '{collection_name}': {e}")
    finally:
        cursor.close()


def detect_ext(data: bytes) -> str:
    """Detect file extension from magic bytes."""
    if data.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if data.startswith(b'\x89PNG'):
        return '.png'
    if data.startswith(b'GIF8'):
        return '.gif'
    if data.startswith(b'BM'):
        return '.bmp'
    if data.startswith(b'\x00\x00\x01\x00'):
        return '.ico'
    if data.startswith(b'\x49\x49\x2A\x00') or data.startswith(b'\x4D\x4D\x00\x2A'):
        return '.tif'
    if data.startswith(b'pdf'):
        return '.pdf'
    if data.startswith(b'\x50\x4B\x03\x04'):
        return '.zip'
    return '.bin'

def save_blob_to_file(doc_id, field, data):
    """Save binary data to file and return relative path."""
    return f"media/{doc_id}_{field}.bin"
    ext = detect_ext(data)
    img_name = f"{doc_id}_{field}{ext}"
    img_path = os.path.join(MEDIA_DIR, img_name)
    with open(img_path, 'wb') as imgf:
        imgf.write(data)
    return f"media/{img_name}"

def default_json(obj):
    """Custom JSON serializer for special BSON types."""
    if isinstance(obj, datetime.datetime):
        return obj.isoformat()
    if isinstance(obj, ObjectId):
        return str(obj)
    if isinstance(obj, Timestamp):
        return obj.as_datetime().isoformat()
    if isinstance(obj, Binary):
        return base64.b64encode(obj).decode('utf-8')
    if isinstance(obj, Regex):
        return str(obj.pattern)
    raise TypeError(f"Type {type(obj)} not serializable")

def insert_batch_auto(pg_conn, batch, table_name, schema):
    if not batch:
        return

    keys = ['_id'] + list(schema.keys())
    columns = ','.join([f'"{k}"' for k in keys])
    placeholders = ','.join(['%s'] * len(keys))
    values = []

    for doc in batch:
        row = [str(doc.get('_id'))]

        for k in schema.keys():
            v = doc.get(k)

            try:
                # --- Handle Binary (BLOB → file path) ---
                if isinstance(v, Binary):
                    row.append(save_blob_to_file(doc.get('_id', 'unknown'), k, bytes(v)))
                    continue

                # --- Handle raw bytes (BLOB → file path) ---
                if isinstance(v, bytes):
                    row.append(save_blob_to_file(doc.get('_id', 'unknown'), k, v))
                    continue

                # --- Handle Decimal, ObjectId, Timestamp, Regex ---
                if isinstance(v, Decimal128):
                    row.append(float(v.to_decimal()))
                    continue
                if isinstance(v, ObjectId):
                    row.append(str(v))
                    continue
                if isinstance(v, Timestamp):
                    row.append(v.as_datetime().isoformat())
                    continue
                if isinstance(v, Regex):
                    row.append(str(v.pattern))
                    continue

                # --- Handle dict/list with JSON serialization ---
                if isinstance(v, (dict, list)):
                    row.append(json.dumps(v, default=default_json) if v is not None else None)
                    continue

                # --- Handle None ---
                if v is None:
                    row.append(None)
                    continue

                # --- Handle datetime directly ---
                if hasattr(v, 'isoformat'):
                    row.append(v.isoformat())
                    continue

                # --- Handle strings ---
                if isinstance(v, str):
                    is_url = v.startswith(('http://', 'https://'))
                    is_base64 = not is_url and len(v) > 1000 and re.fullmatch(r'[A-Za-z0-9+/=\n\r]+', v)
                    if is_base64:
                        # For base64: store as-is in DB
                        row.append(v)
                    else:
                        row.append(v)
                    continue

                # --- Fallback ---
                row.append(str(v))

            except Exception as e:
                # Fallback for any failure
                try:
                    if isinstance(v, (Binary, bytes)):
                        row.append(base64.b64encode(bytes(v)).decode('utf-8'))
                    else:
                        row.append(str(v))
                except Exception:
                    row.append(None)

        values.append(row)

    sql = f'INSERT INTO "{table_name}" ({columns}) VALUES ({placeholders}) ON CONFLICT (_id) DO NOTHING'

    try:
        with pg_conn.cursor() as cur:
            execute_batch(cur, sql, values)
        pg_conn.commit()
    except Exception as e:
        pg_conn.rollback()
        # Row-by-row retry
        for idx, row in enumerate(values):
            try:
                with pg_conn.cursor() as cur:
                    cur.execute(sql, row)
                pg_conn.commit()
            except Exception as row_e:
                pg_conn.rollback()
                # log problematic row here if needed



def main():
    mongo_client = connect_mongo()
    mongo_db = mongo_client[MONGO_DB]
    pg_conn = connect_pgsql()
    try:
        # Log migration mode
        mode_desc = "Schema + Data" if MIGRATION_MODE == 'schema_data' else "Schema Only"
        logger.info(f"Migration mode: {mode_desc}")
        
        collection_names = mongo_db.list_collection_names()
        logger.info(f"Found collections: {collection_names}")
        for cname in collection_names:
            migrate_collection_auto(mongo_db, pg_conn, cname)
    finally:
        pg_conn.close()
        mongo_client.close()

if __name__ == '__main__':
    main()
