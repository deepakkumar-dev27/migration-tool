# import os
# from pymongo import MongoClient
# from bson.binary import Binary

# # CONFIGURATION
# MONGO_URI = "mongodb+srv://usedev30:T4L39a7gXQtMGwCW@cluster0.bhgmzuc.mongodb.net/?retryWrites=true&w=majority&appName=Cluster0"
# MONGO_DB = "sample_mflix"
# COLLECTION = "embedded_movies"
# IMAGE_PATH = "media/architecture.png"  # Relative to script location
# FIELD_NAME = "imaged"


# def insert_image_blob():
#     # Connect to MongoDB
#     client = MongoClient(MONGO_URI)
#     db = client[MONGO_DB]
#     collection = db[COLLECTION]

#     # Read image as binary
#     script_dir = os.path.dirname(os.path.abspath(__file__))
#     img_full_path = os.path.join(script_dir, IMAGE_PATH)
#     with open(img_full_path, 'rb') as f:
#         img_data = f.read()

#     # Create BSON Binary
#     blob = Binary(img_data)

#     # Update all existing documents to set the image blob in the 'imaged' field
#     result = collection.update_many({}, {"$set": {FIELD_NAME: blob}})
#     print(f"Updated {result.modified_count} documents in '{COLLECTION}' with image blob in '{FIELD_NAME}' field.")

# if __name__ == "__main__":
#     insert_image_blob()
import base64
from mongo_to_pgsql import connect_mongo

# 1. Connect to MongoDB
client = connect_mongo()
db = client["sample_mflix"]
collection = db["embedded_movies"]

# 2. Fetch all documents containing the blob
for doc in collection.find({}):
    # 3. Extract blob data
    blob_data = doc.get("imaged")  # Use correct field name

    if blob_data is None:
        print(f"Skipping doc with _id={doc.get('_id')} - no blob data found.")
        continue

    # If stored as base64 string, decode first:
    if isinstance(blob_data, str):
        # Try to decode only if it looks like base64
        import re
        if re.fullmatch(r'[A-Za-z0-9+/=\n\r]+', blob_data) and len(blob_data) % 4 == 0:
            try:
                blob_data = base64.b64decode(blob_data)
            except Exception as e:
                print(f"Skipping doc with _id={doc.get('_id')} - invalid base64: {e}")
                continue
        else:
            print(f"Skipping doc with _id={doc.get('_id')} - not valid base64 string.")
            continue

    # Choose a unique filename for each image
    unique_id = str(doc.get("_id", "unknown"))
    name_part = doc.get("name", unique_id)
    filename = f"output_{name_part}"
    # Optionally, add .png/.jpg extension if known
    if not filename.lower().endswith((".png", ".jpg", ".jpeg")):
        filename += ".png"

    # 4. Write blob to a file
    with open(filename, "wb") as f:
        f.write(blob_data)

    print(f"File saved as {filename}")
