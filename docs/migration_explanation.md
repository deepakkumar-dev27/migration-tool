# MongoDB to PostgreSQL Migration Script - Detailed Explanation

This document explains the logic and flow of the migration script (`mongo_to_pgsql.py`) that transfers data from a MongoDB database to a PostgreSQL database, handling large datasets and various data types.

---

## Step-by-Step Script Flow

### 1. **Configuration and Logging**
- **MongoDB and PostgreSQL connection details** are set at the top.
- `BATCH_SIZE` determines how many records are inserted in one go (default: 1000).
- Logging is set up to log both to a file (`migration.log`) and to the console.

### 2. **Connecting to Databases**
- `connect_mongo()`: Connects to MongoDB using the provided URI. Exits on failure.
- `connect_pgsql()`: Connects to PostgreSQL using the provided credentials. Exits on failure.

### 3. **Schema Inference**
- `infer_pg_type(value)`: Determines the PostgreSQL column type for a Python value (e.g., `int` → `BIGINT`, `dict`/`list` → `JSONB`, `Decimal128` → `DOUBLE PRECISION`, etc).
- `infer_schema(sample_docs)`: Samples up to 100 documents from a collection and infers the schema (field names and types) for the corresponding PostgreSQL table.

### 4. **Table Creation**
- `create_table_if_not_exists(pg_conn, table_name, schema)`: Creates a table in PostgreSQL if it does not already exist, using the inferred schema. The `_id` field is always included as the primary key.

### 5. **Migrating Collections**
- `migrate_collection_auto(mongo_db, pg_conn, collection_name)`: 
    - Logs the start of migration for a collection.
    - Samples documents to infer schema.
    - Ensures the table exists in PostgreSQL.
    - Iterates over all documents in the collection, accumulating them in a `batch`.
    - When `batch` reaches `BATCH_SIZE`, calls `insert_batch_auto()` to insert all records at once.
    - Any remaining documents (less than a batch) are inserted at the end.
    - Handles errors and logs progress.

### 6. **Batch Insertion**
- `insert_batch_auto(pg_conn, batch, table_name, schema)`:
    - Prepares a list of values for each document in the batch, converting types as needed:
        - `Decimal128` → float
        - `dict`/`list` → JSON (using `json.dumps`, with special handling for `datetime`)
        - `datetime` → ISO8601 string
    - Inserts all records in the batch into PostgreSQL using `execute_batch`.
    - Uses `ON CONFLICT (_id) DO NOTHING` to avoid duplicate key errors.
    - Handles and logs any errors.

### 7. **Main Function**
- `main()`:
    - Connects to both MongoDB and PostgreSQL.
    - Gets all collection names from the MongoDB database.
    - Calls `migrate_collection_auto()` for each collection.
    - Closes database connections at the end.

---

## Summary Table of Functions

| Function Name              | Purpose                                                        |
|---------------------------|----------------------------------------------------------------|
| connect_mongo             | Connect to MongoDB, log and exit on failure                    |
| connect_pgsql             | Connect to PostgreSQL, log and exit on failure                 |
| infer_pg_type             | Infer PostgreSQL type from Python/MongoDB value                |
| infer_schema              | Infer schema from sample MongoDB documents                     |
| create_table_if_not_exists| Create PostgreSQL table if it doesn't exist                    |
| migrate_collection_auto   | Migrate a single MongoDB collection to PostgreSQL              |
| insert_batch_auto         | Insert a batch of records into PostgreSQL, handling all types  |
| main                      | Orchestrates the entire migration process                      |

---

## How Batching Works
- Documents are read from MongoDB and accumulated in a list (`batch`).
- Once `batch` reaches `BATCH_SIZE` (e.g., 1000), all records are inserted into PostgreSQL at once.
- This process repeats until all documents are migrated.
- Batching improves speed and efficiency for large datasets.

---

## Data Type Handling
- **Decimal128**: Converted to float for PostgreSQL.
- **dict/list**: Converted to valid JSON using `json.dumps` (with special handling for `datetime`).
- **datetime**: Converted to ISO8601 string.
- **Other types**: Inserted as-is or as text.

---

## Error Handling
- All errors are logged with details.
- The script continues migration even if some batches fail (for resilience).

---

## Logging
- Progress and errors are logged to both the terminal and `migration.log` file for review.

---

## Usage
1. Set your MongoDB and PostgreSQL credentials in the script.
2. Run the script: `python3 mongo_to_pgsql.py`
3. Monitor progress in the console and `migration.log`.
4. Inspect your PostgreSQL database for the migrated data.

---

If you have further questions about any part of the script or want more details, let me know!
