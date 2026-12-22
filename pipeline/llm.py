"""The small language model that words the explanations. It runs on this computer and is optional.

    models/explainer/    one .gguf file (add_explainer.bat, or python -m pipeline.get_explainer, downloads and checks it)
                         and, if wanted, a linkguard.json: {"name": "...", "threads": 4, "context": 3072}

The model runs inside LinkGuard's own process on the CPU (library: llama-cpp-python). There is no extra server, no
open port and no internet access, so page text never leaves the machine. If the file or the library is missing the
model is simply off and explanations are written by the rules in pipeline/explain.py.

It is loaded at the first explanation, not at start-up, and its memory is given back after a quiet period.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable

# Text that did not come from us (page text, link text, the model's own earlier words) is wrapped in these two marks.
# It is then turned into tokens as plain text, so a page that contains "<end_of_turn>" or "<|im_start|>system" cannot
# close our message and start one of its own.
OPEN, CLOSE = "\ue000", "\ue001"
_QUOTED = re.compile(f"{OPEN}(.*?){CLOSE}", re.S)


def quote(text: str) -> str:
    return OPEN + str(text or "").replace(OPEN, "").replace(CLOSE, "") + CLOSE


ADD_IT = ("double-click add_explainer.bat in the LinkGuard folder" if os.name == "nt" else
          "run “pip install -r requirements-llm.txt” and “python -m pipeline.get_explainer” in the LinkGuard folder")


class ModelOff(RuntimeError):
    """The model cannot be used; the message says why in plain words."""


class LocalLLM:
    def __init__(self, folder: Path | str | None, idle_minutes: float = 10.0):
        """folder: models/explainer (or the path of a .gguf file). Nothing is loaded until the first explanation."""
        self.folder = Path(folder) if folder else None
        self.idle_seconds = idle_minutes * 60
        self.settings: dict = {}
        self._file: Path | None = None
        self._llm = None
        self._format = None
        self._failed = ""
        self._lock = threading.RLock()        # one piece of work at a time: the model keeps state between calls
        self._last_used = 0.0
        self._timer: threading.Timer | None = None

    # ------------------------------------------------------------ what the screens show
    @property
    def file(self) -> Path | None:
        """The model file. Looked for again while there is none, so a download is picked up without a restart."""
        if self._file is None and self.folder is not None:
            if self.folder.suffix == ".gguf" and self.folder.is_file():
                self._file = self.folder
            elif self.folder.is_dir():
                files = sorted(self.folder.glob("*.gguf"))
                self._file = files[0] if files else None
                cfg = self.folder / "linkguard.json"
                if cfg.exists():
                    try:
                        self.settings = json.loads(cfg.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        self.settings = {}
        return self._file

    @property
    def name(self) -> str:
        file = self.file                      # (also reads the settings)
        return str(self.settings.get("name") or (file.stem if file else ""))

    @property
    def off_reason(self) -> str:
        """Why the model is not used and what to do about it, for the settings screen and the command line."""
        if self._failed:
            return f"the model could not be loaded, so the rules write the text ({self._failed})"
        if self.file is None:
            return f"the model is not installed, so the rules write the text; to add it, {ADD_IT}"
        if importlib.util.find_spec("llama_cpp") is None:
            return f"the library that runs the model is not installed, so the rules write the text; to add it, {ADD_IT}"
        return ""

    @property
    def on(self) -> bool:
        return not self.off_reason

    # ------------------------------------------------------------ loading
    def _load(self):
        if self._llm is not None:
            return
        if not self.on:
            raise ModelOff(self.off_reason)
        try:
            from llama_cpp import Llama
            from llama_cpp.llama_chat_format import Jinja2ChatFormatter
            threads = int(self.settings.get("threads") or 0) or max(1, (os.cpu_count() or 2) // 2)
            llm = Llama(model_path=str(self.file), n_ctx=int(self.settings.get("context") or 3072), n_batch=512,
                        n_threads=threads, n_threads_batch=int(self.settings.get("threads_batch") or 0) or threads,
                        swa_full=True, verbose=False)
            template = llm.metadata.get("tokenizer.chat_template")
            if not template:
                raise ValueError("the model file has no chat template")
            text = llm._model.token_get_text
            eos, bos = (text(t) if t != -1 else "" for t in (llm.token_eos(), llm.token_bos()))
            self._format = Jinja2ChatFormatter(template=template, eos_token=eos, bos_token=bos)
            self._llm = llm
        except Exception as e:
            self._failed = f"{self.file.name}: {type(e).__name__}: {e}"
            raise ModelOff(self.off_reason) from e

    def close(self):
        """Give the memory back. The next explanation loads the model again."""
        with self._lock:
            if self._llm is not None:
                self._llm.close()
                self._llm = None

    def _used(self):
        self._last_used = time.monotonic()
        if self.idle_seconds > 0 and self._timer is None:
            self._watch(self.idle_seconds)

    def _watch(self, seconds: float):
        self._timer = threading.Timer(seconds, self._maybe_close)
        self._timer.daemon = True
        self._timer.start()

    def _maybe_close(self):
        self._timer = None
        quiet = time.monotonic() - self._last_used
        if quiet >= self.idle_seconds:
            self.close()
        elif self._llm is not None:
            self._watch(self.idle_seconds - quiet + 1)

    # ------------------------------------------------------------ use
    def tokens(self, messages: list[dict], prefill: str = "") -> list[int]:
        """The conversation in the model's own format, ending where the model's reply begins."""
        try:
            prompt = self._format(messages=messages, enable_thinking=False).prompt + prefill
        except Exception:                     # some models know no system message: put it before the first question
            first = {"role": "user", "content": f"{messages[0]['content']}\n\n{messages[1]['content']}"}
            prompt = self._format(messages=[first, *messages[2:]], enable_thinking=False).prompt + prefill
        out: list[int] = []
        for i, part in enumerate(_QUOTED.split(prompt)):      # odd parts are quoted text
            if part:
                out += self._llm.tokenize(part.encode("utf-8"), add_bos=False, special=i % 2 == 0)
        return out

    def write(self, messages: list[dict], prefill: str = "", max_tokens: int = 80,
              cancelled: Callable[[], bool] = lambda: False) -> str:
        """The model's reply (one line, always its likeliest wording, so the same facts give the same text).
        `prefill` is the start of the reply, already decided by us. Returns "" when cancelled."""
        with self._lock:
            self._load()
            toks = self.tokens(messages, prefill)
            if len(toks) + max_tokens > self._llm.n_ctx():
                raise ValueError("too much text for one explanation")
            out = prefill
            for piece in self._llm.create_completion(toks, max_tokens=max_tokens, temperature=0.0, stream=True,
                                                     stop=["\n"]):
                if cancelled():
                    return ""
                out += piece["choices"][0]["text"]
            self._used()
            return out.strip()

    def choose(self, messages: list[dict], options: list[str]) -> dict[str, float]:
        """How likely the model finds each one-token answer, e.g. {"A": 0.93, "B": 0.06, "C": 0.01}."""
        import numpy as np
        from llama_cpp import LogitsProcessorList
        with self._lock:
            self._load()
            toks = self.tokens(messages)
            if len(toks) + 1 > self._llm.n_ctx():
                raise ValueError("too much text for one explanation")
            ids = [self._llm.tokenize(o.encode(), add_bos=False, special=False)[-1] for o in options]
            seen = {}

            def look(_, scores):
                seen["x"] = np.array([scores[i] for i in ids], dtype=float)
                return scores

            self._llm.create_completion(toks, max_tokens=1, temperature=0.0, logits_processor=LogitsProcessorList([look]))
            self._used()
        x = np.exp(seen["x"] - seen["x"].max())
        return {o: round(float(p), 4) for o, p in zip(options, x / x.sum())}
