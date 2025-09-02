from flask import Flask, render_template, request, jsonify, Response
from flask_socketio import SocketIO, emit
import threading
import os
import sys
import logging
import time
import subprocess
import signal
import json
# from mongo_to_pgsql import main as run_migration, logger as migration_logger
from cdc_worker import CDCWorker

app = Flask(__name__)
app.config['SECRET_KEY'] = 'your_secret_key'
socketio = SocketIO(app, cors_allowed_origins="*")

# In-memory log buffer for UI
log_buffer = []

# Migration status tracking
migration_status = {
    'status': 'idle',  # idle, running, completed, failed
    'error': None,
    'start_time': None,
    'end_time': None
}

# CDC status tracking
cdc_status = {
    'status': 'idle',  # idle, running, paused, stopped, failed
    'worker': None,
    'thread': None,
    'stats': {
        'inserts': 0,
        'updates': 0,
        'deletes': 0,
        'errors': 0,
        'start_time': None,
        'last_event_time': None
    },
    'error': None
}

# Attach a log handler to forward logs to SocketIO and buffer
class UILogHandler(logging.Handler):
    def emit(self, record):
        msg = self.format(record)
        log_buffer.append(msg)
        socketio.emit('log', {'msg': msg})

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/start_migration', methods=['POST'])
def start_migration():
    config = request.json
    
    # Update the migration script configuration
    import mongo_to_pgsql
    mongo_to_pgsql.MONGO_URI = config.get('mongoUri')
    mongo_to_pgsql.MONGO_DB = config.get('mongoDb')
    mongo_to_pgsql.PG_CONN_INFO['host'] = config.get('pgHost')
    mongo_to_pgsql.PG_CONN_INFO['port'] = int(config.get('pgPort'))
    mongo_to_pgsql.PG_CONN_INFO['dbname'] = config.get('pgDb')
    mongo_to_pgsql.PG_CONN_INFO['user'] = config.get('pgUser')
    mongo_to_pgsql.PG_CONN_INFO['password'] = config.get('pgPassword')
    
    # Set migration mode
    migration_mode = config.get('migrationMode', 'schema_data')
    mongo_to_pgsql.MIGRATION_MODE = migration_mode
    
    # Store config for potential CDC use
    global current_config
    current_config = config
    
    # Start migration in a background thread
    def migration_runner():
        global migration_status
        try:
            migration_status['status'] = 'running'
            migration_status['start_time'] = time.time()
            migration_status['error'] = None
            
            migration_logger.info("Starting migration process...")
            run_migration()
            migration_logger.info("Migration completed successfully!")
            
            migration_status['status'] = 'completed'
            migration_status['end_time'] = time.time()
            
            # Start CDC if mode is schema_data_cdc
            if migration_mode == 'schema_data_cdc':
                migration_logger.info("Starting CDC process...")
                start_cdc_worker(config)
            
            # Emit completion event directly
            socketio.emit('migration_complete', namespace='/')
            migration_logger.info("Migration complete event emitted")
        except Exception as e:
            err_msg = f"Migration failed: {str(e)}"
            migration_logger.error(err_msg)
            
            migration_status['status'] = 'failed'
            migration_status['error'] = err_msg
            migration_status['end_time'] = time.time()
            
            # Log specific error types for better debugging
            if "MongoDB connection failed" in str(e):
                migration_logger.error("MongoDB connection error - check credentials and connectivity")
            elif "PostgreSQL connection failed" in str(e):
                migration_logger.error("PostgreSQL connection error - check credentials and connectivity")
            elif "password authentication failed" in str(e):
                migration_logger.error("Database authentication failed - check username and password")
            
            # Emit failure event directly
            socketio.emit('migration_failed', {'error': err_msg}, namespace='/')
            migration_logger.info("Migration failed event emitted")
    thread = threading.Thread(target=migration_runner)
    thread.start()
    return jsonify({'status': 'started'})

@app.route('/logs')
def get_logs():
    # Return all logs so far for initial load
    return jsonify({'logs': log_buffer})

@app.route('/migration_status')
def get_migration_status():
    # Return current migration status for polling
    return jsonify(migration_status)

def start_cdc_worker(config):
    """Start CDC worker in background thread"""
    global cdc_status
    
    try:
        # Create CDC worker
        pg_config = {
            'host': config.get('pgHost'),
            'port': int(config.get('pgPort')),
            'database': config.get('pgDb'),
            'user': config.get('pgUser'),
            'password': config.get('pgPassword')
        }
        
        worker = CDCWorker(
            mongo_uri=config.get('mongoUri'),
            mongo_db=config.get('mongoDb'),
            pg_config=pg_config,
            setup_signals=False  # Disable signal handlers when running in thread
        )
        
        # Start CDC in background thread
        def cdc_runner():
            global cdc_status
            try:
                cdc_status['status'] = 'running'
                cdc_status['worker'] = worker
                migration_logger.info("CDC: Starting change data capture...")
                worker.start_cdc()
                cdc_status['status'] = 'stopped'
                migration_logger.info("CDC: Change data capture stopped")
            except Exception as e:
                cdc_status['status'] = 'failed'
                cdc_status['error'] = str(e)
                migration_logger.error(f"CDC: Failed to start: {e}")
        
        cdc_thread = threading.Thread(target=cdc_runner, daemon=True)
        cdc_thread.start()
        cdc_status['thread'] = cdc_thread
        
    except Exception as e:
        cdc_status['status'] = 'failed'
        cdc_status['error'] = str(e)
        migration_logger.error(f"Failed to start CDC worker: {e}")

@app.route('/cdc/start', methods=['POST'])
def start_cdc():
    """Start CDC process"""
    global current_config
    if 'current_config' not in globals():
        return jsonify({'error': 'No migration configuration available'}), 400
    
    start_cdc_worker(current_config)
    return jsonify({'status': 'cdc_started'})

@app.route('/cdc/stop', methods=['POST'])
def stop_cdc():
    """Stop CDC process"""
    global cdc_status
    
    if cdc_status['worker']:
        cdc_status['worker'].stop()
        cdc_status['status'] = 'stopped'
        migration_logger.info("CDC: Stop requested")
        return jsonify({'status': 'cdc_stopped'})
    
    return jsonify({'error': 'No CDC worker running'}), 400

@app.route('/cdc/pause', methods=['POST'])
def pause_cdc():
    """Pause CDC process"""
    global cdc_status
    
    if cdc_status['worker'] and cdc_status['status'] == 'running':
        cdc_status['worker'].pause()
        cdc_status['status'] = 'paused'
        migration_logger.info("CDC: Paused")
        return jsonify({'status': 'cdc_paused'})
    
    return jsonify({'error': 'No CDC worker running'}), 400

@app.route('/cdc/resume', methods=['POST'])
def resume_cdc():
    """Resume CDC process"""
    global cdc_status
    
    if cdc_status['worker'] and cdc_status['status'] == 'paused':
        cdc_status['worker'].resume()
        cdc_status['status'] = 'running'
        migration_logger.info("CDC: Resumed")
        return jsonify({'status': 'cdc_resumed'})
    
    return jsonify({'error': 'No paused CDC worker found'}), 400

@app.route('/cdc/status')
def get_cdc_status():
    """Get CDC status and statistics"""
    global cdc_status
    
    if cdc_status['worker']:
        worker_status = cdc_status['worker'].get_status()
        cdc_status['stats'] = worker_status['stats']
    
    return jsonify({
        'status': cdc_status['status'],
        'stats': cdc_status['stats'],
        'error': cdc_status['error']
    })

@app.route('/test_complete')
def test_complete():
    # Test route to manually trigger completion event
    socketio.emit('migration_complete', namespace='/')
    return jsonify({'status': 'test_complete_sent'})

# Global variable to store current config
current_config = None

if __name__ == '__main__':
    # If running locally and PORT is set to 8888 (used by Jupyter),
    # ignore it and fall back to 8080 instead.
    port = int(os.environ.get("PORT", 5000))
    if port == 8888:
        port = 8080
    app.run(host="0.0.0.0", port=port)
