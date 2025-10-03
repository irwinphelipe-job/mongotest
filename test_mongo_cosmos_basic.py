#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Teste básico e direto no MongoDB usando PyMongo.

Operações:
1) Conexão + ping
2) Criar database e collection
3) Inserir documentos (Create)
4) Consultar todos (Read)
5) Ler 1 por _id (Read)
6) Atualizar 1 por _id (Update)
7) Excluir 1 por _id (Delete)
8) Dropar collection
9) Dropar database

Observações:
- Em Mongo, o "database" só "existe" de fato após a primeira escrita.
- Este script usa apenas PyMongo (sem adapters).
"""

import logging
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import List, Dict, Any

from pymongo import MongoClient
from pymongo.errors import PyMongoError

# ================== CONFIG ==================
MONGO_URI = "mongodb://admin:secret@localhost:27017/?authSource=admin"
DB_NAME = "db_teste_pymongo"
COLLECTION_NAME = "colecao_teste_pymongo"
LOG_LEVEL = logging.INFO

# ================== LOGGING ==================
def configure_logging(level: int = LOG_LEVEL) -> logging.Logger:
    logger = logging.getLogger("mongo_pymongo_basic_test")
    logger.setLevel(level)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(level)
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # py>=3.7 em alguns SOs
    except Exception:
        pass
    return logger

logger = configure_logging()

# ================== HELPERS ==================
def tick(msg: str, sleep: float = 0.15):
    logger.info(msg)
    if sleep:
        time.sleep(sleep)

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

# ================== CRUD FUNCS ==================
def connect_client(uri: str) -> MongoClient:
    tick(f"Conectando no Mongo: {uri}")
    client = MongoClient(uri, uuidRepresentation="standard")
    # Health check
    client.admin.command("ping")
    logger.info("Ping OK (Mongo respondeu).")
    return client

def ensure_db_and_collection(client: MongoClient, db_name: str, coll_name: str):
    tick(f"Preparando database e collection: db={db_name!r}, coll={coll_name!r}")
    db = client[db_name]
    if coll_name not in db.list_collection_names():
        db.create_collection(coll_name)
        logger.info("Collection criada: %s", coll_name)
    else:
        logger.info("Collection já existia: %s", coll_name)
    return db, db[coll_name]

def insert_sample_docs(coll) -> List[Dict[str, Any]]:
    tick("Inserindo documentos de exemplo...")
    docs = [
        {"_id": str(uuid.uuid4()), "pk": "frutas", "tipo": "maçã",   "preco": 3.50, "em_estoque": True,  "criado_em": now_iso()},
        {"_id": str(uuid.uuid4()), "pk": "frutas", "tipo": "banana", "preco": 2.99, "em_estoque": True,  "criado_em": now_iso()},
        {"_id": str(uuid.uuid4()), "pk": "frutas", "tipo": "laranja","preco": 4.20, "em_estoque": False, "criado_em": now_iso()},
    ]
    res = coll.insert_many(docs, ordered=True)
    logger.info("Inseridos %d documentos. _ids=%s", len(res.inserted_ids), res.inserted_ids)
    return docs

def find_all(coll) -> List[Dict[str, Any]]:
    tick("Consultando todos os documentos...")
    docs = list(coll.find({}))
    logger.info("Total de docs retornados: %d", len(docs))
    for d in docs:
        logger.info(" - _id=%s | pk=%s | tipo=%s | preco=%.2f | estoque=%s",
                    d.get("_id"), d.get("pk"), d.get("tipo"), float(d.get("preco", 0)), d.get("em_estoque"))
    return docs

def read_one(coll, _id: str) -> Dict[str, Any]:
    tick(f"Lendo 1 documento por _id: {_id}")
    doc = coll.find_one({"_id": _id})
    if not doc:
        raise ValueError(f"Documento {_id} não encontrado.")
    logger.info("Doc lido: _id=%s | tipo=%s | preco=%.2f", doc["_id"], doc.get("tipo"), float(doc.get("preco", 0)))
    return doc

def update_one(coll, _id: str) -> None:
    tick(f"Atualizando 1 documento por _id: {_id}")
    # Ex.: aumenta preço em 10% e alterna estoque
    doc = coll.find_one({"_id": _id})
    if not doc:
        raise ValueError(f"Documento {_id} não encontrado para update.")
    novo_preco = round(float(doc.get("preco", 0)) * 1.10, 2)
    novo_estoque = not bool(doc.get("em_estoque"))
    upd = coll.update_one(
        {"_id": _id},
        {"$set": {"preco": novo_preco, "em_estoque": novo_estoque, "atualizado_em": now_iso()}}
    )
    logger.info("Matched=%d, Modified=%d", upd.matched_count, upd.modified_count)

def delete_one_doc(coll, _id: str) -> None:
    tick(f"Excluindo 1 documento por _id: {_id}")
    res = coll.delete_one({"_id": _id})
    logger.info("Deletados=%d", res.deleted_count)

def drop_collection(db, coll_name: str) -> None:
    tick(f"Droppando collection: {coll_name!r}")
    db.drop_collection(coll_name)
    # confirmar
    still_exists = coll_name in db.list_collection_names()
    if still_exists:
        raise RuntimeError("Falha ao dropar a collection (ainda existe).")
    logger.info("Collection drop OK.")

def drop_database(client: MongoClient, db_name: str) -> None:
    tick(f"Droppando database: {db_name!r}")
    client.drop_database(db_name)
    # confirmar
    still_exists = db_name in client.list_database_names()
    if still_exists:
        raise RuntimeError("Falha ao dropar o database (ainda existe).")
    logger.info("Database drop OK.")

# ================== MAIN ==================
def main():
    logger.info("==== INÍCIO DO TESTE: PyMongo CRUD ====")
    client = None
    db = None

    try:
        # Conexão + ping
        client = connect_client(MONGO_URI)

        # DB e Collection
        db, coll = ensure_db_and_collection(client, DB_NAME, COLLECTION_NAME)

        # Inserts
        inserted_docs = insert_sample_docs(coll)

        # Read All
        all_docs = find_all(coll)

        # Read One + Update
        target_id = all_docs[0]["_id"] if all_docs else inserted_docs[0]["_id"]
        _ = read_one(coll, target_id)
        update_one(coll, target_id)
        _ = read_one(coll, target_id)  # conferir atualização

        # Delete One
        to_delete = inserted_docs[-1]["_id"]
        delete_one_doc(coll, to_delete)

        # Conferir contagem final
        final_count = coll.count_documents({})
        logger.info("Contagem final de documentos na collection: %d", final_count)

        # Drop Collection
        drop_collection(db, COLLECTION_NAME)

        # Drop Database
        drop_database(client, DB_NAME)

        logger.info("==== TESTE CONCLUÍDO COM SUCESSO ====")

    except PyMongoError as e:
        logger.error("PyMongoError: %s", e, exc_info=True)
    except Exception as e:
        logger.error("Erro: %s", e, exc_info=True)
    finally:
        if client:
            client.close()
            logger.info("Conexão com Mongo encerrada.")

if __name__ == "__main__":
    main()
