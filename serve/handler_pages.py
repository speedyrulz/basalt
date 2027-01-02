"""The server's own routes: /props, the control bodies, the console's pages, logs and events, model lookups."""
from __future__ import annotations

import time
from urllib.parse import parse_qs, unquote, urlsplit

from serve.api_keys import KeysChanged
from serve.api.responses import error_body as responses_error_body
from serve.bench_history import facts_of, measured, others_ran, setup_hash
from serve.engine.errors import EngineDied, EngineStuck, GpuBusy, ModelBusy, ServerPaused
from serve.config_edit import Conflict
from serve.config_text import NeedsRestart
from serve.docs_api import INDEX as DOCS_INDEX, DocsError
from serve.service_core import LOG_FIRST_LINES, LOG_MAX_LINES
from serve.handler_body import BadBody
from serve.handler_catalog import CATALOG_ROUTES, catalog_routes
from serve.security import may_save, on_this_machine, own_page
from serve.startup import RETRY_AFTER_S
from serve.totals import totals_with_cost
from serve.util.console import tagged


CONFIG_ROUTES = {
    "/api/config/read": "the config can be read",
    "/api/config/check": "a config can be checked",
    "/api/config/merge": "a config edit can be merged",
    "/api/config/save": "the config can be changed",
    "/api/config/reload": "a model's changed settings can be taken",
}
KEY_ROUTES = {
    "/api/keys/create": "API keys can be made",
    "/api/keys/revoke": "API keys can be revoked",
}
# The console's JSON POST routes: the config editor's and the model catalog's.
PAGE_ROUTES = {**CONFIG_ROUTES, **CATALOG_ROUTES}
CONTROL_BODY_MAX = 64 << 10                 # the body limit for control routes (/load, /unload, /api/pricing, ...)
# What this server offers beyond the OpenAI, Anthropic and llama.cpp APIs, listed under /props "basalt"
CAPABILITIES = ["answer_now", "logprobs", "documents"]


def page_routes(router, shared):
    """The mixin over make_handler's router and shared."""
    class PageRoutes(catalog_routes(router, shared)):
        """The Handler methods behind the console's own routes and the model lookups."""

        def _health(self):
            if router.registering and not router.services:
                return self._json(503, {"status": "starting", "service": "basalt", "api_key": bool(shared.api_key),
                                        "startup": router.registry.status()}, {"Retry-After": str(RETRY_AFTER_S)})
            shown = router.shown()
            load = shown.load_progress()
            body = {"status": "ok", "max_context": shown.engine.max_context, "model": shown.model,
                    "images": shown.vision is not None, "api_key": bool(shared.api_key),
                    "loaded": shown.loaded(), "loading": shown.loading, "service": "basalt",
                    "percent": load.get("percent") if load else None, "swap": router.swap_status(),
                    **router.extra_fields()}
            if router.limited_context(shown) is not None:
                body["context_limited"] = True
            if shown.loading and getattr(shared, "health_loading_503", False):
                # --health-loading 503: a proxy in front takes any 200 as ready; this is the load, in the shape it reads
                pct = body["percent"]
                message = {"ngram": "loading the n-gram table", "wake": "waking the model"}.get(
                    (load or {}).get("kind"), "loading the model's weights")
                return self._json(503, {**body, "status": "loading",
                                        "progress": pct / 100.0 if isinstance(pct, (int, float)) else None,
                                        "message": message},
                                  {"Retry-After": str(RETRY_AFTER_S)})
            self._json(200, body)

        def _status(self):
            shown = router.shown()
            with shown.status_lock:
                s = dict(shown.status)
                live = list(shown.live_reqs.values())
                if live:                          # batch mode: self.status is a start-time copy;
                    st = dict(live[-1][0])        # serve the newest request
                    st.setdefault("started", shown.status.get("started"))
                    s.update(st)
                elif not s.get("busy"):           # no request running: a finished copy is stale
                    s.update(phase=None, generated=0)
                # the rate belongs to the service, as in metrics(): any running request decoding,
                # though the one shown may still be reading its prompt
                decoding = any(st.get("first_token") is not None for st, _ in live) or \
                           (not live and s.get("first_token"))
            now = time.time()
            if s.get("busy"):
                s["elapsed_s"] = round(now - s["started"], 1)
                if decoding:
                    s["tokens_per_s"] = round(shown._tok_s(), 1)
                    s["tokens_per_s_mean"] = round(shown._tok_s_mean(), 1)
            for k in ("started", "first_token"):
                s.pop(k, None)
            self._json(200, s)

        def _v1_status(self):
            status = router.shown().v1_status() if router.services else {"service": "basalt"}
            startup = {"startup": router.registry.status()} if router.registry is not None else {}
            build = router.build()
            editor = getattr(shared, "config_text", None)
            changes = editor.changes() if editor is not None else None
            config = {"config": changes} if changes is not None else {}
            reloader = getattr(shared, "reloader", None)
            if reloader is not None and (job := reloader.status()):
                config["config_reload"] = job
            self._json(200, {**status, "engine": build["version"] if build else None, "models": router.models(), "swap": router.swap_status(), **startup,
                             **config, **router.extra_fields()})

        def _props(self):
            name = parse_qs(urlsplit(self.path).query).get("model", [None])[0]
            svc = router.shown() if name is None else router.service_for(name)
            if svc is None:
                self._json(404, {"error": {"message": "model not found"}})
                return
            try:
                if not router.multi:
                    svc.wait_load()                          # a load in progress is waited for, not refused
            except (GpuBusy, EngineStuck, EngineDied) as e:
                self._json(503, {"error": {"type": "server_error", "message": self._reason(e)}})
                return
            if not svc.loaded() and not getattr(svc.engine, "unloaded", False):
                self._json(503, {"error": {"message": "the engine is not running"}})
                return
            names = {"repetition_penalty": "repeat_penalty", "penalty_last_n": "repeat_last_n"}
            params = {names.get(k, k): v for k, v in svc.sampling_defaults.items()
                      if k in ("temperature", "top_p", "top_k", "min_p", "seed", "repetition_penalty",
                               "presence_penalty", "frequency_penalty", "penalty_last_n")}
            params["n_predict"] = -1
            props = {"default_generation_settings": {"n_ctx": svc.engine.max_context, "params": params},
                     "total_slots": sum(r.slot_stats()["total"] for r in router.replicas_for(svc)),
                     "model_alias": svc.model, "chat_template": svc.template.source,
                     "modalities": {"vision": svc.vision is not None, "video": svc.video_on()},
                     "models_autoload": hasattr(svc.engine, "restart"),
                     "is_sleeping": not svc.loaded(), "chat_template_caps": {**svc.dialect.caps, **svc.effort_caps()}}
            if getattr(svc.engine, "model_path", None) and not self.caller.key_id:
                props["model_path"] = svc.engine.model_path
            build = router.build()
            version = build["version"] if build else None
            if version:
                props["build_info"] = "basalt " + str(version)
            # "video" only where a video can be read: image input on, a model that reads video, FFmpeg found
            props["basalt"] = {"version": str(version) if version else None,
                               "capabilities": list(CAPABILITIES) + (["video"] if svc.video_on() else [])}
            self._json(200, props)

        def _control_body(self) -> bool:
            """Read the unused body before replying so the client sees no TCP reset."""
            chunked = self._chunked()
            length = 0
            if not chunked:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._json(400, {"error": {"message": "invalid Content-Length"}})
                    return False
                if not 0 <= length <= CONTROL_BODY_MAX:
                    self._json(413, {"error": {"message": "control request body is limited to 64 KiB"}})
                    return False
            timeout = self.connection.gettimeout()
            try:
                self.connection.settimeout(2.0)
                self.rfile.raw.deadline = time.monotonic() + 2.0
                if chunked:
                    self._read_chunked(CONTROL_BODY_MAX, keep=False)
                    complete = True
                else:
                    self._send_continue()
                    complete = len(self.rfile.read(length)) == length
            except BadBody as e:
                self.close_connection = True
                self._json(e.status, {"error": {"message": f"control request: {e}"}})
                return False
            except OSError:
                complete = False
            finally:
                self.rfile.raw.deadline = None
                self.connection.settimeout(timeout)
            if not complete:
                self.close_connection = True
                self._json(400, {"error": {"message": "incomplete control request body"}})
            return complete

        def _own_page(self, what) -> bool:
            """Require a JSON body and no foreign Origin, so another site's page cannot control the model."""
            if not self._is_json_content_type():
                self._drain_body()
                self._json(415, {"error": {"message": "send application/json"}})
                return False
            # Origin must be this server's address (http/https) or a trusted origin; proxy-added headers prove nothing
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            if origin:
                host = (self.headers.get("Host") or "").strip().lower()
                scheme, sep, rest = origin.lower().partition("://")
                same_host = bool(sep and host and scheme in ("http", "https") and rest == host)
                trusted = any(origin.lower() == t.strip().rstrip("/").lower() for t in shared.trusted_origins)
                if not same_host and not trusted:
                    self._drain_body()
                    self._json(403, {"error": {"message": f"{what} only from the server's own page"}})
                    return False
            return True

        def _account(self, req: dict):
            """The configured model whose figures a control names, else the one shown; None once a 404 is sent. A model
            change since the page's dialog opened must not redirect an edit to another account."""
            if "model" not in req:
                return router.shown()
            name = req["model"]
            if not isinstance(name, str) or not name.strip():
                raise ValueError("model: a non-empty model name")
            router.await_model(name)
            svc = next((s for s in list(router.services) if s.model == name), None)
            if svc is None:
                self._json(404, {"error": {"message": "model not found"}})
            return svc

        def _history(self, view) -> None:
            """GET ?model=NAME: what `view` shows of the configured model, or of the one the page shows."""
            name = parse_qs(urlsplit(self.path).query).get("model", [None])[0]
            svc = router.shown() if name is None else next((s for s in list(router.services) if s.model == name), None)
            if svc is None:
                return self._json(404, {"error": {"message": "model not found"}})
            self._json(200, {"model": svc.model, **view(svc)})

        def _bench_store(self, req: dict) -> None:
            """POST /api/bench {model?, rev, took_s, rows}: keep a run the page has just finished. The server adds the time,
            the build, the setup and whether anything else ran."""
            result = measured(req)
            svc = self._account(req)
            if svc is None:
                return
            facts = facts_of(router, svc)
            self._json(200, {"model": svc.model, **svc.bench.add({
                "at": int(time.time()), "build": router.build(), "facts": facts,
                "setup": setup_hash(svc.bench.setup, facts["cards"], svc.vram_reserve),
                "shared": others_ran(router, result["took_s"]), **result})})

        def _logs(self):
            """GET /api/logs?after=<id>&limit=<n>: the newest lines after that id, and the newest id."""
            query = parse_qs(urlsplit(self.path).query)

            def number(name, default):
                try:
                    return max(0, int(query.get(name, [default])[0]))
                except ValueError:
                    return default
            after = number("after", None) if "after" in query else None
            limit = min(number("limit", LOG_FIRST_LINES), LOG_MAX_LINES) if after is None else \
                min(number("limit", LOG_MAX_LINES), LOG_MAX_LINES)
            lines, last = shared.logs.since(after or 0, limit)
            self._json(200, {"lines": lines, "last": last})

        def _sse(self):
            if self.sse_open:
                return
            self.sse_open = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")   # proxies pass each event at once
            self._cors()
            self.end_headers()

        def _unknown_model(self, path, name):
            """404 for a name that serves nothing, or no name where several models are configured, in the shape of the
            API called. A request naming no model reaches here only through `Router.service_for`."""
            anthropic = path.startswith("/v1/messages")
            if name is None:
                text = "model: required" if anthropic else "model is required"
            else:
                text = f"model: {name}" if anthropic else f"The model '{name}' does not exist"
            if anthropic:
                self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": text}})
            else:
                self._json(404, responses_error_body(text, "invalid_request_error", "model", "model_not_found"))

        def _models(self) -> list[dict]:
            """The rows of /v1/models. Why a model failed can name the server's files: a named key gets the state alone."""
            rows = router.models()
            if self.caller.key_id:
                for row in rows:
                    row["status"].pop("error", None)
            return rows

        def _one_model(self, name: str) -> None:
            """OpenAI's model retrieve (GET /v1/models/{id}): the row the list has for this id, else OpenAI's 404."""
            name = unquote(name).strip("/")
            row = next((m for m in self._models() if m.get("id") == name), None)
            if row is None:
                return self._json(404, {"error": {"type": "invalid_request_error", "param": None,
                                                  "message": f"The model '{name}' does not exist",
                                                  "code": "model_not_found"}})
            self._json(200, row)

        def _page_post(self, path: str, req: dict) -> None:
            """The console's own JSON POST routes: the config editor's and the model catalog's."""
            if path in CONFIG_ROUTES:
                return self._config_text(path.rpartition("/")[2], req)
            self._catalog_post(path, req)

        def _salty(self, path: str) -> None:
            """The read-only routes of the console chat's tools: the docs (search, read) and what the server was started with
            (the --config file and the command line, secrets dropped)."""
            q = parse_qs(urlsplit(self.path).query)
            one = lambda k: (q.get(k) or [None])[0]
            try:
                if path == "/api/docs/search":
                    return self._json(200, {"results": DOCS_INDEX.search(one("q") or "")})
                if path == "/api/docs/read":
                    return self._json(200, DOCS_INDEX.read(one("path") or "", one("section")))
            except DocsError as e:
                return self._json(e.status, {"error": {"message": e.message}})
            view = getattr(shared, "settings_view", None)
            if not view:
                return self._json(409, {"error": {"message": "this server's settings are not known"}})
            editor = getattr(shared, "config_editor", None)
            self._json(200, editor.view(view) if editor else view)

        def _salty_change(self, path: str, req: dict) -> None:
            """POST /api/salty/propose {target, changes or remove}: what a change to the config file would do, with nothing written.
            POST /api/salty/save, the same and `revision`, makes it. 409 when the file is another one by now, with the change proposed again against it."""
            editor = getattr(shared, "config_editor", None)
            if editor is None:
                return self._json(409, {"error": {"message": "this server's settings are not known"}})
            save = path == "/api/salty/save"
            if set(req) - {"target", "changes", "remove", *(["revision"] if save else [])}:
                raise ValueError('send {"target": BLOCK, "changes": {KEY: VALUE}}, or {"target": BLOCK, "remove": true}')
            target, changes, remove = req.get("target"), req.get("changes"), req.get("remove") or False
            if not isinstance(remove, bool):
                raise ValueError("remove: true or false")
            if not own_page(self.headers):
                return self._json(403, {"error": {"message": "the config can be changed only from the server's own page"}})
            local = may_save(self.client_address, self.headers, shared.api_key, shared.host_names)
            if not save:
                return self._json(200, editor.propose(target, changes, local, remove))
            if not local:
                return self._json(403, {"error": {"message": "without an API key the config can be changed only from a "
                                                             "browser on the server's own machine or its private network"}})
            if router.registering:                       # the start still reads the file for its models
                return self._json(503, {"error": {"message": "the server is still starting: save again in a moment"}})
            try:
                done = editor.save(target, changes, req.get("revision"), remove)
            except Conflict as e:
                try:
                    again = {"proposal": editor.propose(target, changes, local, remove)}
                except ValueError:                       # the change no longer fits the file
                    again = {}
                return self._json(409, {"error": {"message": str(e)}, **again})
            except OSError as e:
                return self._json(500, {"error": {"message": f"the config file can't be written: {e.strerror or e}"}})
            keys = ", ".join(c["key"] for c in done["changes"])
            print(f"[server] {done['file']}: {keys} changed from the console, the file before is {done['backup']} "
                  "(used after a reload of the model or a restart)", flush=True)
            self._json(200, done)

        def _fit(self, req: dict) -> None:
            """POST /api/fit: what the engine says about a start before it is made (serve/fit.py). It runs the engine and its
            answer names files, so it takes who may save the config."""
            if self._may_start("fit", "a start can be planned"):
                self._json(200, shared.fit.answer(req, self._client_cancel()))

        def _tune(self, req: dict) -> None:
            """POST /api/tune: benchmark a few drafting settings of one model, and how that goes (serve/tune.py)."""
            if self._may_start("tuner", "drafting settings can be tuned"):
                self._json(200, shared.tuner.answer(req))

        def _may_start(self, tool: str, what: str) -> bool:
            """Whether this client may use `shared`'s `tool`, which starts engines of its own; else it is answered why not."""
            if getattr(shared, tool, None) is None:
                self._json(409, {"error": {"message": "this server's settings are not known"}})
            elif not may_save(self.client_address, self.headers, shared.api_key, shared.host_names):
                self._json(403, {"error": {"message": f"without an API key {what} only from a browser on the server's own machine "
                                                      "or its private network"}})
            elif router.registering:                     # the start asks the engine about its own models
                self._json(503, {"error": {"message": "the server is still starting: try again in a moment"}})
            else:
                return True
            return False

        def _config_text(self, what: str, req: dict) -> None:
            """The console's config editor, all POSTs of the server's own page: read {revision?} gives the file as text, {previous: true} the version before; check {text}
            its problems by line, or {target, changes or remove} the text a change of Salty's makes; merge {base, text, picks?} an
            edit put on the file as it is now, or with one of Salty's changes too; save {text, revision} writes it, 409 when the file is
            another one by now; reload, see _config_reload."""
            editor = getattr(shared, "config_text", None)
            if editor is None:
                return self._json(409, {"error": {"message": "this server's settings are not known"}})
            if not own_page(self.headers):
                return self._json(403, {"error": {"message": "the config is shown only to the server's own page"}})
            here = on_this_machine(self.client_address, self.headers)
            local = may_save(self.client_address, self.headers, shared.api_key, shared.host_names)
            if what == "read":
                if req.get("previous") is True:
                    return self._json(200, editor.previous(local))
                reloader = getattr(shared, "reloader", None)
                job = reloader.status() if reloader is not None and local else None
                return self._json(200, {**editor.read(req.get("revision"), local), "reload": job})
            if what == "check" and "target" in req:
                return self._json(200, editor.preview(req["target"], req.get("changes"), req.get("remove") is True, local))
            if what == "check":
                return self._json(200, editor.check(req.get("text"), local, here))
            if what == "merge":
                change = (req["target"], req.get("changes"), req.get("remove") is True) if "target" in req else None
                return self._json(200, editor.merge(req.get("base"), req.get("text"), req.get("picks"), local, change))
            if what not in ("save", "reload"):
                return self._json(404, {"error": {"message": "not found"}})
            if not local:
                return self._json(403, {"error": {"message": "without an API key the config can be changed only from a "
                                                             "browser on the server's own machine or its private network"}})
            if router.registering:                       # the start still reads the file for its models
                return self._json(503, {"error": {"message": "the server is still starting: try again in a moment"}})
            if what == "reload":
                return self._config_reload(req)
            try:
                done = editor.save(req.get("text"), req.get("revision"), here)
            except Conflict as e:
                return self._json(409, {"error": {"message": str(e)}})
            except OSError as e:
                return self._json(500, {"error": {"message": f"the config file can't be written: {e.strerror or e}"}})
            print(f"[server] {done['file']}: edited in the console, the file before is {done['backup']} "
                  "(used after a reload of the model or a restart)", flush=True)
            self._json(200, done)

        def _keys(self) -> None:
            """GET /api/keys: the named API keys, the revoked ones too, with each one's use of each model since that model's totals
            began, and why none can be made, if so."""
            rows = [{**k.shown(), "usage": []} for k in shared.named_keys.keys]
            for svc in list(router.services):
                with svc.status_lock:
                    used, since = {k: dict(v) for k, v in svc.key_totals.items()}, int(svc.totals_since)
                for row in rows:
                    if row["id"] in used:
                        row["usage"].append({"model": svc.model, "since": since, **totals_with_cost(
                            used[row["id"]], svc.cost_input_per_million, svc.cost_output_per_million,
                            svc.cost_cache_write_per_million, svc.cost_cache_hit_per_million)})
            self._json(200, {"keys": rows, "unavailable": self._keys_unavailable()}, {"Cache-Control": "no-store"})

        def _keys_unavailable(self) -> dict | None:
            """Why no named key can be made, as an error's code and message; None when one can."""
            if not shared.api_key:
                return {"code": "no_server_key", "message": "named API keys need the server's own key: start it with --api-key "
                                                            "or --api-key-file"}
            if shared.named_keys.path is None:
                return {"code": "no_keys_file", "message": "there is no file to keep API keys in: start the server with "
                                                           "--keys-file FILE or a --config file"}
            return None

        def _keys_change(self, path: str, req: dict) -> None:
            """POST /api/keys/create {name, priority}: a new named key, in this answer and never again.
            POST /api/keys/revoke {id}: its next request gets a 401; a reply already running finishes."""
            create = path == "/api/keys/create"
            if set(req) - {"priority"} != {"name"} if create else set(req) != {"id"}:
                raise ValueError('send {"name": NAME}, with "priority": N if its requests have a limit other than 0' if create
                                 else 'send {"id": ID}')
            why = self._keys_unavailable()
            if why:
                return self._json(409, {"error": why})
            try:
                key, secret = (shared.named_keys.create(req["name"], req.get("priority", 0)) if create
                               else (shared.named_keys.revoke(req["id"]), None))
            except KeysChanged as e:
                return self._json(409, {"error": {"message": str(e)}})
            except OSError as e:
                return self._json(500, {"error": {"message": "the API keys file can't be written, so nothing changed: "
                                                             f"{e.strerror or e}"}})
            if key is None:
                return self._json(404, {"error": {"message": "no API key has this id"}})
            print(tagged("keys", f"{'created' if create else 'revoked'} {key.id} {key.name!r}"), flush=True)
            self._json(200, {**key.shown(), "key": secret} if create else key.shown(), {"Cache-Control": "no-store"})

        def _config_reload(self, req: dict) -> None:
            """POST /api/config/reload {model, revision?, wait_s?}: that model takes its changed settings from the file (serve/reload.py);
            202 once it is under way, and /v1/status says how it goes. {model, cancel: true} ends one that still waits."""
            cancel = req.get("cancel", False)
            if not isinstance(req.get("model"), str) or not isinstance(cancel, bool) or not isinstance(req.get("revision", ""), str) \
                    or set(req) - ({"model", "cancel"} if cancel else {"model", "cancel", "revision", "wait_s"}):
                raise ValueError('send {"model": NAME}, with "revision" and "wait_s" if wanted, or {"model": NAME, "cancel": true}')
            try:
                if cancel:
                    return self._json(200, shared.reloader.cancel(req["model"]))
                done = shared.reloader.start(req["model"], req.get("revision"), **({"wait_s": req["wait_s"]} if "wait_s" in req else {}))
            except LookupError as e:
                return self._json(404, {"error": {"message": str(e)}})
            except NeedsRestart as e:
                return self._json(409, {"error": {"message": str(e)}, "restart": e.names})
            except (Conflict, ModelBusy, GpuBusy, ServerPaused) as e:
                return self._json(409, {"error": {"message": str(e)}})
            self._json(202 if done["status"] == "started" else 200, done)

        def _unsupported(self, family: str) -> None:
            """The 501 for an OpenAI family this server does not implement, naming what it does serve."""
            self._json(501, {"error": {"type": "unsupported", "param": None, "code": "unsupported_endpoint",
                                       "message": f"{family} is not implemented: this server serves "
                                                  "/v1/chat/completions, /v1/completions, /v1/responses "
                                                  "and /v1/messages"}})

    return PageRoutes
