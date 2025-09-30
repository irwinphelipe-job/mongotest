from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from pymongo import MongoClient, ASCENDING, ReplaceOne
from pymongo.errors import DuplicateKeyError


class CosmosAdapterError(Exception):
    """Erro genérico do adapter, para aproximar de CosmosHttpResponseError."""
    pass


# -----------------------------
# Helpers
# -----------------------------
def _partition_field_from_path(partition_key: Any) -> str:
    """
    Aceita formatos comuns do Cosmos:
      - string: "/tenantId"
      - objeto PartitionKey do SDK (tem .path), se for passado
    """
    if partition_key is None:
        return None
    if isinstance(partition_key, str):
        return partition_key.lstrip("/")

    # Tentativa: objeto PartitionKey do SDK (azure.cosmos.partition_key.PartitionKey)
    path = getattr(partition_key, "path", None)
    if isinstance(path, str):
        return path.lstrip("/")

    # Fallback
    return str(partition_key).lstrip("/")


def _ensure_ids(body: Dict[str, Any]) -> Dict[str, Any]:
    """
    Garante que exista 'id' como string (Cosmos exige string).
    Usa o mesmo valor em _id do Mongo para facilitar leituras por id.
    """
    doc = dict(body)  # copy
    if "id" not in doc or not isinstance(doc["id"], str):
        doc["id"] = str(doc.get("id") or uuid.uuid4())
    # alinhar _id com id para consultas mais eficientes
    doc["_id"] = doc["id"]
    return doc


def _parameters_to_dict(parameters: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    if not parameters:
        return {}
    out = {}
    for p in parameters:
        # aceita {"name":"@id", "value":"..."} ou {"@id":"..."} (mais tolerante)
        if "name" in p and "value" in p:
            out[p["name"]] = p["value"]
        else:
            # formato tolerante
            for k, v in p.items():
                out[k] = v
    return out


def _parse_simple_cosmos_sql(query: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """
    Converte um SQL *bem simples* do Cosmos em filtro Mongo.
    Suporta:
      SELECT * FROM c WHERE c.field = @param AND c.other = @p2
    Operador suportado: '='; junção com 'AND'.
    """
    q = query.strip()
    # válido sem where: "SELECT * FROM c"
    if re.fullmatch(r"(?is)\s*select\s+\*\s+from\s+c\s*", q):
        return {}

    # pega WHERE c.xxx = @p ... (apenas AND)
    m = re.search(r"(?is)select\s+\*\s+from\s+c\s+where\s+(.+)$", q)
    if not m:
        raise CosmosAdapterError("Somente 'SELECT * FROM c [WHERE ...]' é suportado neste adapter.")

    conds = m.group(1)
    parts = re.split(r"(?i)\s+AND\s+", conds)
    filt: Dict[str, Any] = {}
    for p in parts:
        # c.foo = @bar
        mm = re.fullmatch(r"\s*c\.(?P<field>[A-Za-z0-9_\.]+)\s*=\s*(?P<param>@[A-Za-z0-9_]+)\s*", p)
        if not mm:
            raise CosmosAdapterError(f"Condição não suportada: {p!r}")
        field = mm.group("field")
        param = mm.group("param")
        if param not in params:
            raise CosmosAdapterError(f"Parâmetro {param} não foi fornecido em 'parameters'.")
        filt[field] = params[param]
    return filt


# -----------------------------
# Adapter API
# -----------------------------
class MongoCosmosClient:
    """
    Imita parcialmente azure.cosmos.CosmosClient, porém usando MongoDB por baixo.
    """

    def __init__(self, mongo_uri: str, **kwargs: Any) -> None:
        # kwargs são ignorados (ex.: consistency_level), para manter assinatura parecida
        self._client = MongoClient(mongo_uri, tls=kwargs.get("tls", False))

    def create_database_if_not_exists(self, id: str) -> "MongoCosmosDatabase":
        self._client.get_database(id)  # cria sob demanda no Mongo
        return MongoCosmosDatabase(self._client, id)

    def get_database_client(self, database: str) -> "MongoCosmosDatabase":
        return MongoCosmosDatabase(self._client, database)


@dataclass
class MongoCosmosDatabase:
    _client: MongoClient
    id: str

    # Cosmos: create_container_if_not_exists(id, partition_key=PartitionKey(path="/..."), ...)
    def create_container_if_not_exists(self, id: str, partition_key: Any, **kwargs: Any) -> "MongoCosmosContainer":
        pk_field = _partition_field_from_path(partition_key)
        db = self._client[self.id]
        coll = db[id]

        # Garante índices aproximando a semântica do Cosmos:
        #   - id + partition_key únicos
        #   - se não houver pk, id único
        try:
            if pk_field:
                coll.create_index([("id", ASCENDING), (pk_field, ASCENDING)], unique=True, name="uniq_id_pk")
                coll.create_index([(pk_field, ASCENDING)], name="idx_pk")
            else:
                coll.create_index([("id", ASCENDING)], unique=True, name="uniq_id")
        except Exception:
            # se já existe, ignoramos
            pass

        return MongoCosmosContainer(self._client, self.id, id, pk_field)

    def get_container_client(self, container: str) -> "MongoCosmosContainer":
        # Sem informação do PK aqui; ainda funciona, apenas sem garantias adicionais
        return MongoCosmosContainer(self._client, self.id, container, None)


@dataclass
class MongoCosmosContainer:
    _client: MongoClient
    database_id: str
    container_id: str
    partition_key_field: Optional[str] = None

    # --- writes ---
    def create_item(self, body: Dict[str, Any]) -> Dict[str, Any]:
        doc = _ensure_ids(body)
        if self.partition_key_field:
            if self.partition_key_field not in doc:
                raise CosmosAdapterError(f"Item deve conter a chave de partição '{self.partition_key_field}'.")
        try:
            self._coll().insert_one(doc)
        except DuplicateKeyError as e:
            raise CosmosAdapterError(f"Item com id já existe (id={doc['id']!r}).") from e
        return doc

    def upsert_item(self, body: Dict[str, Any]) -> Dict[str, Any]:
        doc = _ensure_ids(body)
        if self.partition_key_field and self.partition_key_field not in doc:
            raise CosmosAdapterError(f"Item deve conter a chave de partição '{self.partition_key_field}'.")
        filt = {"id": doc["id"]}
        if self.partition_key_field:
            filt[self.partition_key_field] = doc[self.partition_key_field]
        self._coll().replace_one(filt, doc, upsert=True)
        return doc

    def replace_item(self, item: str, body: Dict[str, Any]) -> Dict[str, Any]:
        # item = id (compatível com Cosmos)
        doc = _ensure_ids(body)
        if doc["id"] != item:
            # mantemos comportamento estrito como no Cosmos
            raise CosmosAdapterError("O 'id' do body deve coincidir com o 'item' informado.")
        filt = {"id": item}
        if self.partition_key_field:
            if self.partition_key_field not in doc:
                raise CosmosAdapterError(f"Body deve conter a chave de partição '{self.partition_key_field}'.")
            filt[self.partition_key_field] = doc[self.partition_key_field]
        res = self._coll().replace_one(filt, doc, upsert=False)
        if res.matched_count == 0:
            raise CosmosAdapterError("Item não encontrado para replace.")
        return doc

    def delete_item(self, item: str, partition_key: Any) -> None:
        pk_field = self._ensure_pk_field()
        pk_value = self._coerce_pk_value(pk_field, partition_key)
        res = self._coll().delete_one({"id": item, pk_field: pk_value} if pk_field else {"id": item})
        if res.deleted_count == 0:
            raise CosmosAdapterError("Item não encontrado para delete.")

    # --- reads ---
    def read_item(self, item: str, partition_key: Any) -> Dict[str, Any]:
        pk_field = self._ensure_pk_field()
        pk_value = self._coerce_pk_value(pk_field, partition_key)
        doc = self._coll().find_one({"id": item, pk_field: pk_value} if pk_field else {"id": item}, {"_id": 0})
        if not doc:
            raise CosmosAdapterError("Item não encontrado.")
        return doc

    def read_all_items(self, max_item_count: Optional[int] = None) -> Iterable[Dict[str, Any]]:
        cursor = self._coll().find({}, {"_id": 0})
        if max_item_count is not None:
            cursor = cursor.limit(int(max_item_count))
        for d in cursor:
            yield d

    # --- queries ---
    def query_items(
        self,
        query: str,
        parameters: Optional[List[Dict[str, Any]]] = None,
        enable_cross_partition_query: Optional[bool] = None,
        **kwargs: Any
    ) -> Iterable[Dict[str, Any]]:
        params = _parameters_to_dict(parameters)
        filt = _parse_simple_cosmos_sql(query, params)
        cursor = self._coll().find(filt, {"_id": 0})
        for d in cursor:
            yield d

    # --- utils ---
    def _coll(self):
        return self._client[self.database_id][self.container_id]

    def _ensure_pk_field(self) -> Optional[str]:
        return self.partition_key_field

    @staticmethod
    def _coerce_pk_value(pk_field: Optional[str], pk_value: Any) -> Any:
        if pk_field is None:
            return None
        # no Cosmos, o partition_key pode ser simples (string/num) ou objeto; aqui assumimos simples
        return pk_value
