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

# --- CONFIGURATION ---
# mongo connection info
MONGO_URI = "mongodb+srv://usedev30:T4L39a7gXQtMGwCW@cluster0.bhgmzuc.mongodb.net/?retryWrites=true&w=majority&appName=Cluster0"
MONGO_DB = "sample_mflix"  # TODO: set your database name

# pg sql connection info
PG_CONN_INFO = {
    'dbname': 'mydb',   # TODO: set your PostgreSQL db
    'user': 'myuser',   # TODO: set your PostgreSQL user
    'password': 'mypassword', # TODO: set your PostgreSQL password
    'host': 'localhost',
    'port': 5432
}
BATCH_SIZE = 1000

# --- LOGGING SETUP ---
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.FileHandler("migration.log"), logging.StreamHandler(sys.stdout)]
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
        sys.exit(1)

def connect_pgsql():
    try:
        conn = psycopg2.connect(**PG_CONN_INFO)
        logger.info("Connected to PostgreSQL.")
        return conn
    except Exception as e:
        logger.error(f"PostgreSQL connection failed: {e}")
        sys.exit(1)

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
    schema = infer_schema(sample_docs)
    create_table_if_not_exists(pg_conn, collection_name, schema)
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
            if isinstance(v, Decimal128):
                row.append(float(v.to_decimal()))
            elif isinstance(v, ObjectId):
                row.append(str(v))
            elif isinstance(v, Timestamp):
                row.append(v.as_datetime().isoformat())
            elif isinstance(v, Binary,blob_data):
                import base64, os
                # Try to save as file in media/ using _id and field name, auto-detect image type
                try:
                    img_bytes = bytes(v)
                    img_dir = os.path.join(os.path.dirname(__file__), 'media')
                    os.makedirs(img_dir, exist_ok=True)
                    # Auto-detect image type by magic bytes
                    def detect_ext(data):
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
                        return '.bin'
                    ext = detect_ext(img_bytes)
                    img_name = str(doc.get('_id', 'unknown')) + '_' + k + ext
                    img_path = os.path.join(img_dir, img_name)
                    with open(img_path, 'wb') as imgf:
                        imgf.write(img_bytes)
                    # Store relative path for portability
                    row.append('media/' + img_name)
                except Exception as img_e:
                    logger.error(f"Failed to save Binary field '{k}' for doc _id={doc.get('_id')}: {img_e}")
                    # Fallback: store as base64 string
                    row.append(base64.b64encode(v).decode('utf-8'))
            elif isinstance(v, Regex):
                row.append(str(v.pattern))
            elif isinstance(v, (dict, list)):
                def default_json(obj):
                    import datetime
                    if isinstance(obj, datetime.datetime):
                        return obj.isoformat()
                    if isinstance(obj, ObjectId):
                        return str(obj)
                    if isinstance(obj, Timestamp):
                        return obj.as_datetime().isoformat()
                    if isinstance(obj, Binary):
                        import base64
                        return base64.b64encode(obj).decode('utf-8')
                    if isinstance(obj, Regex):
                        return str(obj.pattern)
                    raise TypeError(f"Type {type(obj)} not serializable")
                # Only dump if not None
                if v is None:
                    row.append(None)
                else:
                    row.append(json.dumps(v, default=default_json))
            elif v is None:
                # Always use SQL NULL for None
                row.append(None)
            elif hasattr(v, 'isoformat'):
                # For datetime objects directly (not in dict/list)
                row.append(v.isoformat())
            elif k == 'poster' and isinstance(v, str):
                import re, base64, os
                # Heuristic: treat as base64 if not a URL and is long
                is_url = v.startswith('http://') or v.startswith('https://')
                is_base64 = not is_url and len(v) > 1000 and re.fullmatch(r'[A-Za-z0-9+/=\n\r]+', v)
                if is_base64:
                    try:
                        # Save as image file in media/ using _id or fallback to a hash
                        img_bytes = base64.b64decode(v)
                        img_dir = os.path.join(os.path.dirname(__file__), 'media')
                        os.makedirs(img_dir, exist_ok=True)
                        img_name = str(doc.get('_id', 'unknown')) + '.jpg'
                        img_path = os.path.join(img_dir, img_name)
                        with open(img_path, 'wb') as imgf:
                            imgf.write(img_bytes)
                        # Store relative path for portability
                        row.append('media/' + img_name)
                    except Exception as img_e:
                        logger.error(f"Failed to decode/save base64 image for doc _id={doc.get('_id')}: {img_e}")
                        row.append(None)
                else:
                    row.append(v)
            else:
                # Fallback: convert to string
                row.append(str(v))
        values.append(row)
    sql = f'INSERT INTO "{table_name}" ({columns}) VALUES ({placeholders}) ON CONFLICT (_id) DO NOTHING'
    try:
        with pg_conn.cursor() as cur:
            execute_batch(cur, sql, values)
        pg_conn.commit()
    except Exception as e:
        logger.error(f"Failed to insert batch into '{table_name}': {e}")
        pg_conn.rollback()
        # Try row-by-row to find the problematic row(s)
        for idx, row in enumerate(values):
            try:
                with pg_conn.cursor() as cur:
                    cur.execute(sql, row)
                pg_conn.commit()
            except Exception as row_e:
                # Log the row, error, and column mapping
                logger.error(
                    f"Failed to insert row {idx} into '{table_name}': {row_e}\n"
                    f"Row data: {dict(zip(keys, row))}"
                )
                pg_conn.rollback()


def main():
    mongo_client = connect_mongo()
    mongo_db = mongo_client[MONGO_DB]
    pg_conn = connect_pgsql()
    try:
        collection_names = mongo_db.list_collection_names()
        logger.info(f"Found collections: {collection_names}")
        for cname in collection_names:
            migrate_collection_auto(mongo_db, pg_conn, cname)
    finally:
        pg_conn.close()
        mongo_client.close()

if __name__ == '__main__':
    main()
