import hmac
import json
from pathlib import Path
from typing import Any, Dict

from flask import (
    Flask,
    abort,
    redirect,
    render_template,
    request,
    url_for,
)

from customer_service.repository import CustomerServiceRepository


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
EDITABLE_FIELDS = {
    "facts",
    "unknowns",
    "conditions",
    "strategy",
    "reference_reply",
    "scope",
    "volatility",
    "expires_at",
    "confidence",
}
JSON_FIELDS = {"facts", "unknowns", "conditions"}


def validate_admin_bind(host: str, token: str) -> None:
    normalized_host = str(host or "").strip().lower()
    if normalized_host not in LOOPBACK_HOSTS and not str(token or "").strip():
        raise ValueError("non-loopback memory admin binding requires a token")


def mask_identifier(value: str) -> str:
    text = str(value or "")
    if len(text) <= 6:
        return "***" if text else "—"
    return "{}…{}".format(text[:3], text[-3:])


def create_memory_admin_app(repository: Any, token: str = "") -> Flask:
    project_root = Path(__file__).resolve().parent.parent
    app = Flask(
        __name__,
        template_folder=str(project_root / "templates"),
        static_folder=str(project_root / "static"),
        static_url_path="/static",
    )
    access_token = str(token or "").strip()
    metrics_repository = CustomerServiceRepository(repository.db_path)

    @app.before_request
    def require_token():
        if not access_token or request.endpoint == "static":
            return None
        authorization = request.headers.get("Authorization", "")
        bearer = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
        query_token = request.args.get("token", "")
        supplied = bearer or query_token
        if not supplied or not hmac.compare_digest(supplied, access_token):
            return "Unauthorized", 401
        return None

    @app.template_filter("pretty_json")
    def pretty_json(value):
        return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)

    app.jinja_env.globals["mask_identifier"] = mask_identifier

    def redirect_with_token(endpoint: str, **values):
        query_token = request.args.get("token", "")
        if query_token:
            values["token"] = query_token
        return redirect(url_for(endpoint, **values), code=303)

    def parse_filters() -> Dict[str, Any]:
        return {
            "query": request.args.get("q", "").strip(),
            "status": request.args.get("status") or None,
            "course_key": request.args.get("course_key") or None,
            "item_id": request.args.get("item_id") or None,
            "question_type": request.args.get("question_type") or None,
            "scope": request.args.get("scope") or None,
            "volatility": request.args.get("volatility") or None,
        }

    def render_index(selected_memory=None, usage=None):
        filters = parse_filters()
        page = max(1, request.args.get("page", default=1, type=int) or 1)
        per_page = request.args.get("per_page", default=30, type=int) or 30
        per_page = min(100, max(1, per_page))
        total = repository.count_memories(**filters)
        memories = repository.list_memories(
            **filters,
            limit=per_page,
            offset=(page - 1) * per_page,
        )
        return render_template(
            "memories.html",
            memories=memories,
            selected_memory=selected_memory,
            usage=usage or [],
            filters=filters,
            page=page,
            per_page=per_page,
            total=total,
            metrics=metrics_repository.get_operational_metrics(),
            access_token=request.args.get("token", ""),
        )

    @app.get("/")
    def root():
        return redirect_with_token("memories")

    @app.get("/memories")
    def memories():
        return render_index()

    @app.get("/memories/<int:memory_id>")
    def memory_detail(memory_id: int):
        memory = repository.get_memory(memory_id)
        if memory is None:
            abort(404)
        usage = repository.list_memory_usage(memory_id)
        for row in usage:
            row["chat_mask"] = mask_identifier(row.get("chat_id"))
            row.pop("chat_id", None)
        return render_index(selected_memory=memory, usage=usage)

    @app.post("/memories/<int:memory_id>/edit")
    def edit_memory(memory_id: int):
        if repository.get_memory(memory_id) is None:
            abort(404)
        updates = {}
        for field_name in EDITABLE_FIELDS:
            if field_name not in request.form:
                continue
            raw_value = request.form.get(field_name, "")
            if field_name in JSON_FIELDS:
                try:
                    updates[field_name] = json.loads(raw_value)
                except json.JSONDecodeError:
                    abort(400)
            elif field_name == "expires_at":
                updates[field_name] = raw_value.strip() or None
            elif field_name == "confidence":
                try:
                    updates[field_name] = float(raw_value)
                except ValueError:
                    abort(400)
            else:
                updates[field_name] = raw_value.strip()
        if not updates:
            abort(400)
        try:
            updated = repository.update_memory(memory_id, **updates)
        except ValueError:
            abort(400)
        if not updated:
            abort(404)
        return redirect_with_token("memory_detail", memory_id=memory_id)

    @app.post("/memories/<int:memory_id>/status")
    def set_memory_status(memory_id: int):
        status = request.form.get("status", "")
        if status not in {"active", "pending", "disabled"}:
            abort(400)
        if not repository.set_status(memory_id, status):
            abort(404)
        return redirect_with_token("memory_detail", memory_id=memory_id)

    @app.post("/memories/<int:memory_id>/delete")
    def delete_memory(memory_id: int):
        if not repository.delete_memory(memory_id):
            abort(404)
        return redirect_with_token("memories")

    @app.post("/memories/<int:memory_id>/merge")
    def merge_memory(memory_id: int):
        try:
            target_id = int(request.form.get("target_id", ""))
        except ValueError:
            abort(400)
        try:
            repository.merge_memories(memory_id, target_id)
        except KeyError:
            abort(404)
        except ValueError:
            abort(400)
        return redirect_with_token("memory_detail", memory_id=target_id)

    return app
