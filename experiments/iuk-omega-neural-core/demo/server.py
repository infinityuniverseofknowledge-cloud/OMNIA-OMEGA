#!/usr/bin/env python3
"""Small, loopback-only stdlib server for OMEGA Neural Core demo."""
from __future__ import annotations
import ast
import json
import os
import re
import threading
import uuid
import inference as model_inference
from datetime import datetime, timezone
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("OMEGA_DEMO_DATA_DIR", str(ROOT / "data"))).resolve()
STATE_FILE = DATA_DIR / "state-v1.json"
MAX_BODY = 1_000_000
MAX_ITEMS = 500
MAX_STATE_BYTES = 4_000_000
MAX_SNAPSHOTS = 25
MAX_SNAPSHOT_BYTES = 4_000_000
MAX_PERSISTENT_BYTES = 64_000_000
MAX_CONNECTIONS = 16
REQUEST_TIMEOUT_SECONDS = 5
LOCK = threading.RLock()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fresh_state():
    return {"schema_version": 1, "revision": 0, "updated_at": now(),
            "memory": [], "tasks": [], "experiments": []}


def valid_text(value, limit=4000):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def validate_state(obj):
    if not isinstance(obj, dict) or type(obj.get("schema_version")) is not int or obj.get("schema_version") != 1:
        raise ValueError("Versão de esquema ausente ou incompatível.")
    if type(obj.get("revision")) is not int or obj["revision"] < 0:
        raise ValueError("Revisão inválida.")
    for section in ("memory", "tasks", "experiments"):
        items = obj.get(section)
        if not isinstance(items, list) or len(items) > MAX_ITEMS:
            raise ValueError(f"Seção {section} inválida ou excede {MAX_ITEMS} itens.")
        seen = set()
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not re.fullmatch(r"[0-9a-f-]{36}", item["id"]):
                raise ValueError(f"Registro inválido em {section}.")
            if item["id"] in seen:
                raise ValueError(f"ID repetido em {section}.")
            seen.add(item["id"])
            if not valid_text(item.get("text"), 4000):
                raise ValueError(f"Texto inválido em {section}.")
            if not isinstance(item.get("created_at"), str):
                raise ValueError(f"Data inválida em {section}.")
            if section == "tasks" and item.get("status") not in ("aberta", "em andamento", "concluída"):
                raise ValueError("Status de tarefa inválido.")
            if section == "experiments":
                if item.get("status") not in ("planejado", "executado", "inconclusivo"):
                    raise ValueError("Status de experimento inválido.")
                if not isinstance(item.get("result", ""), str) or len(item.get("result", "")) > 4000:
                    raise ValueError("Resultado de experimento inválido.")
    return obj


def load_state():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not STATE_FILE.exists():
        return fresh_state()
    try:
        if STATE_FILE.stat().st_size > MAX_STATE_BYTES:
            raise ValueError("Estado persistente excede o limite de 4 MB.")
        return validate_state(json.loads(STATE_FILE.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError(f"Estado persistente inválido; nenhuma alteração feita: {exc}") from exc


def write_state(state):
    validate_state(state)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    encoded = (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > MAX_STATE_BYTES:
        raise ValueError("Estado persistente excederia o limite de 4 MB.")
    tmp.write_bytes(encoded)
    os.replace(tmp, STATE_FILE)


def snapshot(state, label="snapshot"):
    validate_state(state)
    folder = DATA_DIR / "snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    existing = list(folder.glob("*.json"))
    if len(existing) >= MAX_SNAPSHOTS:
        raise ValueError(f"Limite de {MAX_SNAPSHOTS} snapshots atingido; nenhum snapshot foi apagado.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    sid = f"{stamp}-{uuid.uuid4().hex[:8]}"
    payload = {"snapshot_version": 1, "id": sid, "label": label[:80], "created_at": now(), "state": state}
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    stored = 0
    for path in existing:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise RuntimeError("Não foi possível verificar o armazenamento de snapshots.") from exc
        if size > MAX_SNAPSHOT_BYTES:
            raise RuntimeError("Snapshot existente excede o limite de 4 MB; operação recusada sem alterar dados.")
        stored += size
    if len(encoded) > MAX_SNAPSHOT_BYTES:
        raise ValueError("Snapshot excederia o limite de 4 MB.")
    if stored + len(encoded) > MAX_PERSISTENT_BYTES:
        raise ValueError("Limite persistente agregado de snapshots (64 MB) atingido; nada foi apagado.")
    (folder / f"{sid}.json").write_bytes(encoded)
    return {"id": sid, "label": payload["label"], "created_at": payload["created_at"]}


def read_snapshot(snapshot_id):
    path = DATA_DIR / "snapshots" / (snapshot_id + ".json")
    if path.stat().st_size > MAX_SNAPSHOT_BYTES:
        raise ValueError("Snapshot excede o limite de 4 MB.")
    try:
        snap = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Snapshot contém JSON inválido.") from exc
    if not isinstance(snap, dict) or type(snap.get("snapshot_version")) is not int or snap.get("snapshot_version") != 1:
        raise ValueError("Snapshot incompatível.")
    if snap.get("id") != snapshot_id or not isinstance(snap.get("label"), str) or len(snap["label"]) > 80:
        raise ValueError("Metadados do snapshot inválidos.")
    if not isinstance(snap.get("created_at"), str) or len(snap["created_at"]) > 64:
        raise ValueError("Data do snapshot inválida.")
    return validate_state(snap.get("state"))


def list_snapshots():
    folder = DATA_DIR / "snapshots"
    if not folder.exists():
        return []
    rows = []
    files = sorted(folder.glob("*.json"), reverse=True)
    if len(files) > MAX_SNAPSHOTS:
        raise RuntimeError(f"Armazenamento contém mais de {MAX_SNAPSHOTS} snapshots; limite excedido.")
    total = 0
    for p in files:
        try:
            size = p.stat().st_size
            if size > MAX_SNAPSHOT_BYTES:
                raise RuntimeError("Snapshot excede o limite de 4 MB.")
            total += size
            if total > MAX_PERSISTENT_BYTES:
                raise RuntimeError("Snapshots excedem o limite persistente agregado de 64 MB.")
            x = json.loads(p.read_text(encoding="utf-8"))
            rows.append({"id": x["id"], "label": x.get("label", "snapshot"), "created_at": x["created_at"]})
        except RuntimeError:
            raise
        except (OSError, KeyError, json.JSONDecodeError):
            continue
    return rows


def norm(s):
    return " ".join(s.casefold().split())


def contradiction_hint(text, existing):
    # Deliberately narrow heuristic: only flags a shared normalized phrase with a negation marker.
    neg = re.compile(r"\b(não|nao|nunca|jamais|never|not)\b", re.I)
    incoming = bool(neg.search(text))
    incoming_base = norm(neg.sub("", text))
    if not incoming_base:
        return False
    for old in existing:
        old_text = old.get("text", "")
        old_neg = bool(neg.search(old_text))
        old_base = norm(neg.sub("", old_text))
        if old_base == incoming_base and old_neg != incoming:
            return True
    return False


def add_item(section, text, status=None, result=None):
    if section not in ("memory", "tasks", "experiments"):
        raise ValueError("Seção desconhecida.")
    if not valid_text(text):
        raise ValueError("Texto obrigatório (máximo 4000 caracteres).")
    with LOCK:
        state = load_state()
        key = norm(text)
        for existing in state[section]:
            if norm(existing["text"]) == key:
                return {"item": existing, "duplicate": True, "contradiction": False, "revision": state["revision"]}
        if sum(map(len, (state["memory"], state["tasks"], state["experiments"]))) >= MAX_ITEMS:
            raise ValueError(f"Limite total de {MAX_ITEMS} registros atingido.")
        contradiction = section == "memory" and contradiction_hint(text, state[section])
        item = {"id": str(uuid.uuid4()), "text": text.strip(), "created_at": now()}
        if section == "tasks":
            item["status"] = status if status in ("aberta", "em andamento", "concluída") else "aberta"
        if section == "experiments":
            item["status"] = status if status in ("planejado", "executado", "inconclusivo") else "planejado"
            item["result"] = result.strip() if isinstance(result, str) else ""
            if len(item["result"]) > 4000:
                raise ValueError("Resultado excede 4000 caracteres.")
        state[section].append(item)
        state["revision"] += 1
        state["updated_at"] = now()
        write_state(state)
        return {"item": item, "duplicate": False, "contradiction": contradiction, "revision": state["revision"]}


def import_state(data):
    incoming = validate_state(data)
    with LOCK:
        current = load_state()
        imported = {s: 0 for s in ("memory", "tasks", "experiments")}
        duplicates = 0
        contradicted = 0
        for section in imported:
            fingerprints = {norm(x["text"]) for x in current[section]}
            for row in incoming[section]:
                fingerprint = norm(row["text"])
                if fingerprint in fingerprints:
                    duplicates += 1
                    continue
                if section == "memory" and contradiction_hint(row["text"], current[section]):
                    contradicted += 1
                clean = dict(row)
                clean["id"] = str(uuid.uuid4())
                current[section].append(clean)
                fingerprints.add(fingerprint)
                imported[section] += 1
        if sum(map(len, (current["memory"], current["tasks"], current["experiments"]))) > MAX_ITEMS:
            raise ValueError(f"Importação excederia o limite de {MAX_ITEMS} itens.")
        if sum(imported.values()):
            current["revision"] += 1
            current["updated_at"] = now()
            write_state(current)
        return {"imported": imported, "duplicates": duplicates, "contradictions_flagged": contradicted,
                "revision": current["revision"]}


_ALLOWED_BINOPS = {ast.Add: lambda a,b:a+b, ast.Sub: lambda a,b:a-b,
                   ast.Mult: lambda a,b:a*b, ast.Div: lambda a,b:a/b}

def safe_number(node, budget):
    budget[0] += 1
    if budget[0] > 80:
        raise ValueError("Expressão longa demais.")
    if isinstance(node, ast.Constant) and type(node.value) is int and abs(node.value) <= 10**12:
        return Fraction(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = safe_number(node.operand, budget)
        return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINOPS:
        left, right = safe_number(node.left, budget), safe_number(node.right, budget)
        try:
            out = _ALLOWED_BINOPS[type(node.op)](left, right)
        except ZeroDivisionError as exc:
            raise ValueError("Divisão por zero.") from exc
        if max(out.numerator.bit_length(), out.denominator.bit_length()) > 4096:
            raise ValueError("Resultado excede limite de segurança.")
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
        left, right = safe_number(node.left, budget), safe_number(node.right, budget)
        if right.denominator != 1 or abs(right.numerator) > 12:
            raise ValueError("Expoente limitado a inteiro entre -12 e 12.")
        if left == 0 and right < 0:
            raise ValueError("Zero não pode ter expoente negativo.")
        out = left ** right.numerator
        if max(out.numerator.bit_length(), out.denominator.bit_length()) > 4096:
            raise ValueError("Resultado excede limite de segurança.")
        return out
    raise ValueError("Use apenas inteiros, parênteses e + - * / **; nomes e chamadas não são aceitos.")


def verify_equation(expression):
    if not isinstance(expression, str) or len(expression) > 300:
        raise ValueError("Informe uma igualdade curta, como 2*(3+4)=14.")
    if expression.count("=") != 1:
        raise ValueError("Informe exatamente uma igualdade (=).");
    left, right = expression.split("=", 1)
    if not left.strip() or not right.strip():
        raise ValueError("Os dois lados da igualdade são obrigatórios.")
    try:
        a = safe_number(ast.parse(left, mode="eval").body, [0])
        b = safe_number(ast.parse(right, mode="eval").body, [0])
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("Expressão aritmética inválida.") from exc
    return {"verified": a == b, "left_exact": str(a), "right_exact": str(b),
            "scope": "Aritmética racional exata em expressões restritas; não é provador geral."}


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """Loopback demo server with bounded worker and idle-request resources."""
    def __init__(self, *args, **kwargs):
        self._connection_slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(*args, **kwargs)
    def process_request(self, request, client_address):
        if not self._connection_slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connection_slots.release()
            raise
    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "OmegaDemo/1.0"
    def log_message(self, fmt, *args):
        pass
    def setup(self):
        self.request.settimeout(REQUEST_TIMEOUT_SECONDS)
        super().setup()
    def _response_headers(self, content_type="application/json; charset=utf-8"):
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("Cache-Control", "no-store")
    def _local_host_ok(self):
        host=self.headers.get("Host", "").lower()
        port=self.server.server_port
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")
    def _origin_ok(self):
        host=self.headers.get("Host", "").lower()
        origin=self.headers.get("Origin")
        fetch_site=self.headers.get("Sec-Fetch-Site")
        return (self._local_host_ok() and origin == f"http://{host}"
                and fetch_site in (None, "same-origin"))
    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self._response_headers(); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def body_json(self):
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise ValueError("Content-Type deve ser application/json.")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None or not re.fullmatch(r"[0-9]{1,10}", raw_length.strip()):
            raise ValueError("Content-Length ausente ou inválido.")
        length = int(raw_length)
        if length == 0 or length > MAX_BODY:
            raise ValueError("Requisição excede 1 MB.")
        raw = self.rfile.read(length)
        try: value=json.loads(raw or b"{}")
        except json.JSONDecodeError as exc: raise ValueError("JSON inválido.") from exc
        if not isinstance(value,dict): raise ValueError("O corpo JSON deve ser um objeto.")
        return value
    def do_GET(self):
        if not self._local_host_ok(): self.send_json(403,{"error":"Host não local recusado."}); return
        path = urlsplit(self.path).path
        if path == "/api/status":
            inference_status = model_inference.status()
            training_state = "concluído (artefatos verificados)" if inference_status["trusted"] else "não verificado"
            self.send_json(200, {"app":"OMEGA Neural Core Demo", "demo_version":"1.1.0",
                "inference":inference_status,
                "training":{"state":training_state,"metrics":inference_status["metrics"],
                            "hashes":inference_status["hashes"],
                            "note":"Métricas exibidas somente com hashes fixados e verificados."},
                "memory":{"mode":"recuperação local explícita; distinta de parâmetros aprendidos","schema_version":1}}); return
        if path == "/api/memory":
            try:
                state = load_state()
                self.send_json(200, {"schema_version":1,"revision":state["revision"],"updated_at":state["updated_at"],"memory":state["memory"],"tasks":state["tasks"],"experiments":state["experiments"]})
            except RuntimeError as e: self.send_json(500,{"error":str(e)})
            return
        if path == "/api/snapshots":
            try: self.send_json(200,{"snapshots":list_snapshots()})
            except RuntimeError as e: self.send_json(500,{"error":str(e)})
            return
        if path == "/api/export":
            try:
                state=load_state(); self.send_json(200,state)
            except RuntimeError as e: self.send_json(500,{"error":str(e)})
            return
        if path.startswith("/api/"):
            self.send_json(404,{"error":"Endpoint não encontrado."}); return
        files={"/":"index.html","/index.html":"index.html","/app.js":"app.js","/styles.css":"styles.css"}
        name=files.get(path)
        if not name: self.send_error(404); return
        try: data=(ROOT/name).read_bytes()
        except OSError: self.send_error(404); return
        ctype="text/html; charset=utf-8" if name.endswith("html") else ("text/javascript; charset=utf-8" if name.endswith("js") else "text/css; charset=utf-8")
        self.send_response(200); self._response_headers(ctype); self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_POST(self):
        if not self._origin_ok(): self.send_json(403,{"error":"Host/origem não local recusado."}); return
        path=urlsplit(self.path).path
        try: data=self.body_json()
        except (ValueError, TypeError) as e: self.send_json(400,{"error":str(e)}); return
        try:
            if path == "/api/generate":
                prompt=data.get("prompt"); tokens=data.get("max_new_tokens")
                if not isinstance(prompt,str) or len(prompt)>model_inference.MAX_PROMPT_CHARS or type(tokens) is not int or not 1<=tokens<=model_inference.MAX_NEW_TOKENS:
                    raise ValueError(f"Protocolo inválido: prompt até {model_inference.MAX_PROMPT_CHARS} caracteres e max_new_tokens inteiro de 1 a {model_inference.MAX_NEW_TOKENS}.")
                try:
                    result = model_inference.generate(prompt,tokens)
                except model_inference.InferenceUnavailable as e:
                    self.send_json(503,{"available":False,"error":str(e)}); return
                self.send_json(200,result); return
            if path == "/api/memory": result=add_item("memory",data.get("text")); self.send_json(201 if not result["duplicate"] else 200,result); return
            if path == "/api/tasks": result=add_item("tasks",data.get("text"),data.get("status")); self.send_json(201 if not result["duplicate"] else 200,result); return
            if path == "/api/experiments": result=add_item("experiments",data.get("text"),data.get("status"),data.get("result")); self.send_json(201 if not result["duplicate"] else 200,result); return
            if path == "/api/snapshots":
                with LOCK: state=load_state(); result=snapshot(state,str(data.get("label","manual")))
                self.send_json(201,result); return
            if path == "/api/restore":
                sid=data.get("id")
                if not isinstance(sid,str) or not re.fullmatch(r"[0-9TZ-]+-[0-9a-f]{8}",sid): raise ValueError("ID de snapshot inválido.")
                with LOCK:
                    restored=read_snapshot(sid)
                    snapshot(load_state(),"antes da restauração")
                    restored["revision"] = load_state()["revision"]+1
                    restored["updated_at"] = now(); write_state(restored)
                self.send_json(200,{"restored":sid,"revision":restored["revision"]}); return
            if path == "/api/import":
                result=import_state(data); self.send_json(200,result); return
            if path == "/api/update":
                section=data.get("section"); item_id=data.get("id")
                allowed={"tasks":{"aberta","em andamento","concluída"},"experiments":{"planejado","executado","inconclusivo"}}
                if section not in allowed or not isinstance(item_id,str): raise ValueError("Seção ou ID inválido.")
                with LOCK:
                    state=load_state(); item=next((x for x in state[section] if x["id"]==item_id),None)
                    if item is None: raise ValueError("Registro não encontrado.")
                    status=data.get("status")
                    if status not in allowed[section]: raise ValueError("Estado inválido.")
                    item["status"]=status
                    if section=="experiments" and isinstance(data.get("result"),str):
                        if len(data["result"])>4000: raise ValueError("Resultado excede 4000 caracteres.")
                        item["result"]=data["result"].strip()
                    state["revision"]+=1; state["updated_at"]=now(); write_state(state)
                self.send_json(200,{"updated":item,"revision":state["revision"]}); return
            if path == "/api/math":
                result=verify_equation(data.get("expression")); self.send_json(200,result); return
            self.send_json(404,{"error":"Endpoint não encontrado."})
        except FileNotFoundError: self.send_json(404,{"error":"Snapshot não encontrado."})
        except (ValueError, RuntimeError, OSError, KeyError, json.JSONDecodeError) as e: self.send_json(400,{"error":str(e)})


def main():
    server=BoundedThreadingHTTPServer(("127.0.0.1", 8765),Handler)
    server.daemon_threads=True
    print(f"OMEGA Neural Core Demo em http://127.0.0.1:8765 | dados: {DATA_DIR}",flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()

if __name__ == "__main__": main()
