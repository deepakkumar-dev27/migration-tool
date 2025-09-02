#!/usr/bin/env python3
"""
MongoDB to PostgreSQL Change Data Capture (CDC) Worker
Continuously syncs changes from MongoDB to PostgreSQL using change streams.
"""

import os
import sys
import json
import time
import logging
import threading
import signal
from datetime import datetime
from typing import Dict, Any, Optional
import pymongo
import psycopg2
from psycopg2.extras import RealDictCursor, execute_values
from bson import ObjectId, Decimal128
from bson.errors import InvalidDocument

# CDC Worker State
CDC_STATE_FILE = 'cdc_state.json'
CDC_LOG_FILE = 'cdc.log'

class CDCWorker:
    def __init__(self, mongo_uri: str, mongo_db: str, pg_config: Dict[str, Any], setup_signals: bool = True):
        self.mongo_uri = mongo_uri
        self.mongo_db_name = mongo_db
        self.pg_config = pg_config
        self.running = False
        self.paused = False
        self.resume_token = None
        self.stats = {
            'inserts': 0,
            'updates': 0,
            'deletes': 0,
            'errors': 0,
            'start_time': None,
            'last_event_time': None
        }
        
        # Setup logging
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(levelname)s - %(message)s',
            handlers=[
                logging.FileHandler(CDC_LOG_FILE),
                logging.StreamHandler(sys.stdout)
            ]
        )
        self.logger = logging.getLogger(__name__)
        
        # Load previous state
        self.load_state()
        
        # Setup signal handlers for graceful shutdown (only in main thread)
        if setup_signals:
            try:
                signal.signal(signal.SIGINT, self.signal_handler)
                signal.signal(signal.SIGTERM, self.signal_handler)
            except ValueError:
                # Signal handlers can only be set in main thread
                self.logger.info("CDC: Running in thread mode, signal handlers disabled")
    
    def load_state(self):
        """Load CDC state from file"""
        try:
            if os.path.exists(CDC_STATE_FILE):
                with open(CDC_STATE_FILE, 'r') as f:
                    state = json.load(f)
                    self.resume_token = state.get('resume_token')
                    self.stats.update(state.get('stats', {}))
                    self.logger.info(f"Loaded CDC state with resume token: {self.resume_token}")
        except Exception as e:
            self.logger.error(f"Failed to load CDC state: {e}")
    
    def save_state(self):
        """Save CDC state to file"""
        try:
            state = {
                'resume_token': self.resume_token,
                'stats': self.stats,
                'last_saved': datetime.now().isoformat()
            }
            with open(CDC_STATE_FILE, 'w') as f:
                json.dump(state, f, indent=2, default=str)
        except Exception as e:
            self.logger.error(f"Failed to save CDC state: {e}")
    
    def signal_handler(self, signum, frame):
        """Handle shutdown signals"""
        self.logger.info(f"Received signal {signum}, shutting down gracefully...")
        self.stop()
    
    def connect_mongodb(self):
        """Connect to MongoDB with change stream support"""
        try:
            client = pymongo.MongoClient(self.mongo_uri)
            db = client[self.mongo_db_name]
            
            # Check if MongoDB is running in replica set mode
            is_master = client.admin.command('isMaster')
            if not is_master.get('setName'):
                raise Exception("MongoDB must be running in replica set mode for change streams")
            
            self.logger.info("Connected to MongoDB replica set")
            return client, db
        except Exception as e:
            self.logger.error(f"Failed to connect to MongoDB: {e}")
            raise
    
    def connect_postgresql(self):
        """Connect to PostgreSQL"""
        try:
            conn = psycopg2.connect(**self.pg_config)
            conn.autocommit = True
            self.logger.info("Connected to PostgreSQL")
            return conn
        except Exception as e:
            self.logger.error(f"Failed to connect to PostgreSQL: {e}")
            raise
    
    def convert_mongodb_value(self, value):
        """Convert MongoDB value to PostgreSQL compatible format"""
        if isinstance(value, ObjectId):
            return str(value)
        elif isinstance(value, Decimal128):
            return float(value.to_decimal())
        elif isinstance(value, datetime):
            return value
        elif isinstance(value, (dict, list)):
            return json.dumps(value, default=str)
        else:
            return value
    
    def build_upsert_query(self, table_name: str, document: Dict[str, Any], operation: str = 'insert'):
        """Build PostgreSQL UPSERT query"""
        # Convert MongoDB document to PostgreSQL format
        pg_doc = {}
        for key, value in document.items():
            if key == '_id':
                # Keep _id as _id (not id) to match table schema
                pg_doc['_id'] = str(value)
            else:
                pg_doc[key] = self.convert_mongodb_value(value)
        
        if operation == 'insert':
            # INSERT with ON CONFLICT DO UPDATE
            columns = list(pg_doc.keys())
            # Quote column names to handle special characters
            quoted_columns = [f'"{col}"' for col in columns]
            placeholders = [f'%({col})s' for col in columns]
            
            # Build conflict resolution (update all fields except _id)
            update_set = ', '.join([f'"{col}" = EXCLUDED."{col}"' for col in columns if col != '_id'])
            
            query = f"""
                INSERT INTO "{table_name}" ({', '.join(quoted_columns)})
                VALUES ({', '.join(placeholders)})
                ON CONFLICT ("_id") DO UPDATE SET {update_set}
            """
            return query, pg_doc
        
        elif operation == 'update':
            # UPDATE specific fields
            set_clauses = []
            for key, value in pg_doc.items():
                if key != '_id':
                    set_clauses.append(f'"{key}" = %({key})s')
            
            query = f'UPDATE "{table_name}" SET {", ".join(set_clauses)} WHERE "_id" = %(_id)s'
            return query, pg_doc
        
        elif operation == 'delete':
            query = f'DELETE FROM "{table_name}" WHERE "_id" = %(_id)s'
            return query, {'_id': str(document['_id'])}
    
    def handle_insert_event(self, change: Dict[str, Any], pg_conn):
        """Handle MongoDB insert event"""
        try:
            collection_name = change['ns']['coll']
            document = change['fullDocument']
            
            query, params = self.build_upsert_query(collection_name, document, 'insert')
            
            with pg_conn.cursor() as cursor:
                cursor.execute(query, params)
            
            self.stats['inserts'] += 1
            self.logger.info(f"CDC: Inserted document into {collection_name} (id: {document['_id']})")
            
        except Exception as e:
            self.stats['errors'] += 1
            self.logger.error(f"CDC: Failed to handle insert event: {e}")
            raise
    
    def handle_update_event(self, change: Dict[str, Any], pg_conn):
        """Handle MongoDB update event"""
        try:
            collection_name = change['ns']['coll']
            document_id = change['documentKey']['_id']
            
            # Get the full updated document
            if 'fullDocument' in change and change['fullDocument']:
                # Use full document if available
                document = change['fullDocument']
                query, params = self.build_upsert_query(collection_name, document, 'insert')
            else:
                # Fallback to partial update using updateDescription
                updated_fields = change.get('updateDescription', {}).get('updatedFields', {})
                if not updated_fields:
                    self.logger.warning(f"CDC: No updated fields found for document {document_id}")
                    return
                
                # Add document ID for WHERE clause
                updated_fields['_id'] = document_id
                query, params = self.build_upsert_query(collection_name, updated_fields, 'update')
            
            with pg_conn.cursor() as cursor:
                cursor.execute(query, params)
            
            self.stats['updates'] += 1
            self.logger.info(f"CDC: Updated document in {collection_name} (id: {document_id})")
            
        except Exception as e:
            self.stats['errors'] += 1
            self.logger.error(f"CDC: Failed to handle update event: {e}")
            raise
    
    def handle_delete_event(self, change: Dict[str, Any], pg_conn):
        """Handle MongoDB delete event"""
        try:
            collection_name = change['ns']['coll']
            document_id = change['documentKey']['_id']
            
            query, params = self.build_upsert_query(collection_name, {'_id': document_id}, 'delete')
            
            with pg_conn.cursor() as cursor:
                cursor.execute(query, params)
            
            self.stats['deletes'] += 1
            self.logger.info(f"CDC: Deleted document from {collection_name} (id: {document_id})")
            
        except Exception as e:
            self.stats['errors'] += 1
            self.logger.error(f"CDC: Failed to handle delete event: {e}")
            raise
    
    def process_change_event(self, change: Dict[str, Any], pg_conn):
        """Process a single change event"""
        operation_type = change['operationType']
        
        if operation_type == 'insert':
            self.handle_insert_event(change, pg_conn)
        elif operation_type == 'update':
            self.handle_update_event(change, pg_conn)
        elif operation_type == 'delete':
            self.handle_delete_event(change, pg_conn)
        else:
            self.logger.info(f"CDC: Ignoring operation type: {operation_type}")
        
        # Update resume token and stats
        self.resume_token = change['_id']
        self.stats['last_event_time'] = datetime.now().isoformat()
        
        # Save state periodically
        if (self.stats['inserts'] + self.stats['updates'] + self.stats['deletes']) % 10 == 0:
            self.save_state()
    
    def start_cdc(self, max_retries: int = 5, retry_delay: int = 5):
        """Start CDC process with retry logic"""
        self.running = True
        self.stats['start_time'] = datetime.now().isoformat()
        retry_count = 0
        
        self.logger.info("Starting CDC worker...")
        
        while self.running and retry_count < max_retries:
            try:
                # Connect to databases
                mongo_client, mongo_db = self.connect_mongodb()
                pg_conn = self.connect_postgresql()
                
                # Setup change stream options
                pipeline = []
                options = {'full_document': 'updateLookup'}
                
                if self.resume_token:
                    options['resume_after'] = self.resume_token
                    self.logger.info(f"Resuming CDC from token: {self.resume_token}")
                
                # Start watching changes
                with mongo_db.watch(pipeline, **options) as stream:
                    self.logger.info("CDC: Watching for changes...")
                    retry_count = 0  # Reset retry count on successful connection
                    
                    for change in stream:
                        if not self.running:
                            break
                        
                        # Handle pause functionality
                        while self.paused and self.running:
                            time.sleep(1)
                        
                        if not self.running:
                            break
                        
                        try:
                            self.process_change_event(change, pg_conn)
                        except Exception as e:
                            self.logger.error(f"CDC: Error processing change event: {e}")
                            # Continue processing other events
                            continue
                
            except Exception as e:
                retry_count += 1
                self.logger.error(f"CDC: Connection error (attempt {retry_count}/{max_retries}): {e}")
                
                if retry_count < max_retries:
                    self.logger.info(f"CDC: Retrying in {retry_delay} seconds...")
                    time.sleep(retry_delay)
                else:
                    self.logger.error("CDC: Max retries reached, stopping...")
                    break
            
            finally:
                # Cleanup connections
                try:
                    if 'mongo_client' in locals():
                        mongo_client.close()
                    if 'pg_conn' in locals():
                        pg_conn.close()
                except:
                    pass
        
        self.running = False
        self.save_state()
        self.logger.info("CDC worker stopped")
    
    def stop(self):
        """Stop CDC process"""
        self.running = False
        self.logger.info("Stopping CDC worker...")
    
    def pause(self):
        """Pause CDC process"""
        self.paused = True
        self.logger.info("CDC worker paused")
    
    def resume(self):
        """Resume CDC process"""
        self.paused = False
        self.logger.info("CDC worker resumed")
    
    def get_status(self) -> Dict[str, Any]:
        """Get current CDC status"""
        return {
            'running': self.running,
            'paused': self.paused,
            'stats': self.stats,
            'resume_token': str(self.resume_token) if self.resume_token else None
        }

def main():
    """Main CDC worker entry point"""
    if len(sys.argv) < 4:
        print("Usage: python cdc_worker.py <mongo_uri> <mongo_db> <pg_host> <pg_port> <pg_db> <pg_user> <pg_password>")
        sys.exit(1)
    
    mongo_uri = sys.argv[1]
    mongo_db = sys.argv[2]
    pg_config = {
        'host': sys.argv[3],
        'port': int(sys.argv[4]),
        'database': sys.argv[5],
        'user': sys.argv[6],
        'password': sys.argv[7]
    }
    
    worker = CDCWorker(mongo_uri, mongo_db, pg_config)
    worker.start_cdc()

if __name__ == '__main__':
    main()
