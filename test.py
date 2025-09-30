from mongo_cosmos_adapter import MongoCosmosClient as CosmosClient
MONGO_URI = "mongodb://admin:secret@localhost:27017/?authSource=admin"
client = CosmosClient(MONGO_URI, tls=False)

db = client.create_database_if_not_exists(id="processos")
container = db.create_container_if_not_exists(id="processos", partition_key="/tenantId")
