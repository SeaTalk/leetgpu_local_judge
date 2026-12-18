/* global CodeMirror, renderMathInElement */
(function () {
  "use strict";

  const DIFFICULTIES = ["easy", "medium", "hard"];
  const DIFFICULTY_LABELS = { easy: "Easy", medium: "Medium", hard: "Hard" };
  const STORAGE = {
    drafts: (challengeId, language) => `leetgpu-local:draft:${challengeId}:${language}`,
    solved: "leetgpu-local:solved",
    lastChallenge: "leetgpu-local:last-challenge",
    preferredLanguage: "leetgpu-local:preferred-language",
  };
  const VERDICT_META = {
    accepted: {
      tone: "ok",
      label: "Accepted",
      icon: "check",
      subtitle: "All correctness tests passed.",
    },
    wrong_answer: {
      tone: "error",
      label: "Wrong Answer",
      icon: "x",
      subtitle: "One or more test cases did not match the reference result.",
    },
    compile_error: {
      tone: "error",
      label: "Compile Error",
      icon: "x",
      subtitle: "The compiler rejected this submission. Check the output for diagnostics.",
    },
    runtime_error: {
      tone: "error",
      label: "Runtime Error",
      icon: "x",
      subtitle: "The solution raised an error while it was running.",
    },
    time_limit_exceeded: {
      tone: "warn",
      label: "Time Limit Exceeded",
      icon: "alert",
      subtitle: "The submission ran past the local time limit.",
    },
    out_of_memory: {
      tone: "warn",
      label: "Out of Memory",
      icon: "alert",
      subtitle: "The GPU ran out of memory while running this submission.",
    },
    internal_error: {
      tone: "error",
      label: "Internal Error",
      icon: "alert",
      subtitle: "The local judge could not complete this run.",
    },
  };
  const ICONS = {
    check:
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 4 4L19 6"/></svg>',
    x: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>',
    alert:
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 9v4"/><path d="M12 17h.01"/><path d="M10.3 4.2 2.7 17.4A2 2 0 0 0 4.4 20.4h15.2a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0Z"/></svg>',
    minus: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12h12"/></svg>',
    chip:
      '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="3"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/></svg>',
  };

  const $ = (id) => document.getElementById(id);
  const state = {
    meta: null,
    challenges: [],
    challengeById: new Map(),
    detailCache: new Map(),
    detail: null,
    selectedId: null,
    language: null,
    preferredLanguage: null,
    editor: null,
    editorReady: false,
    suppressDraftSave: false,
    draftTimer: null,
    composing: false,
    autocompleteTimer: null,
    signatureTimer: null,
    selectionToken: 0,
    detailAbort: null,
    activeJob: null,
    runningJobId: null,
    result: null,
    resultTab: null,
    history: {
      open: false,
      challengeId: null,
      entries: [],
      total: 0,
      mode: "all",
      limit: 50,
      loading: false,
      selectedId: null,
      detail: null,
      requestToken: 0,
      detailToken: 0,
    },
    solved: new Set(),
    sidebarLocked: false,
  };

  // ---------------------------------------------------------------------------
  // Small helpers
  // ---------------------------------------------------------------------------

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (character) => {
      switch (character) {
        case "&":
          return "&amp;";
        case "<":
          return "&lt;";
        case ">":
          return "&gt;";
        case '"':
          return "&quot;";
        case "'":
          return "&#39;";
        default:
          return character;
      }
    });
  }

  function formatMs(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return "—";
    if (number === 0) return "0 ms";
    if (number >= 1000) return `${(number / 1000).toFixed(2)} s`;
    if (number >= 100) return `${number.toFixed(1)} ms`;
    if (number >= 1) return `${number.toFixed(2)} ms`;
    if (number >= 0.001) return `${number.toFixed(3)} ms`;
    return `${number.toExponential(2)} ms`;
  }

  function formatError(value) {
    if (value === null || value === undefined) return "—";
    const number = Number(value);
    if (!Number.isFinite(number)) return "—";
    if (number === 0) return "0";
    const absolute = Math.abs(number);
    if (absolute < 0.001 || absolute >= 10000) return number.toExponential(2);
    return number.toPrecision(4);
  }

  function formatTolerance(value) {
    if (value === null || value === undefined) return "—";
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value);
    if (number === 0) return "0";
    if (Math.abs(number) < 0.001) return number.toExponential(0);
    return String(number);
  }

  function formatElapsed(seconds) {
    const safe = Math.max(0, Number(seconds) || 0);
    if (safe >= 60) {
      const minutes = Math.floor(safe / 60);
      const remainder = Math.floor(safe % 60);
      return `${minutes}m ${remainder}s`;
    }
    return `${safe.toFixed(1)}s`;
  }

  function difficultyLabel(difficulty) {
    return DIFFICULTY_LABELS[difficulty] || String(difficulty || "");
  }

  function storageGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (_error) {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (_error) {
      // Local storage is a convenience, not a requirement.
    }
  }

  function storageRemove(key) {
    try {
      window.localStorage.removeItem(key);
    } catch (_error) {
      // Ignore unavailable storage.
    }
  }

  async function api(path, options = {}) {
    const response = await fetch(path, { cache: "no-store", ...options });
    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (_error) {
        data = null;
      }
    }
    if (!response.ok) {
      let detail = data && data.detail !== undefined ? data.detail : text;
      if (Array.isArray(detail)) {
        detail = detail
          .map((item) => {
            if (item && typeof item === "object") {
              const location = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "input";
              return `${location}: ${item.msg || JSON.stringify(item)}`;
            }
            return String(item);
          })
          .join("; ");
      } else if (detail && typeof detail === "object") {
        detail = JSON.stringify(detail);
      }
      throw new Error(detail || response.statusText || `Request failed with ${response.status}`);
    }
    return data;
  }

  function showToast(message, tone = "info") {
    const stack = $("toast-stack");
    if (!stack) return;
    const toast = document.createElement("div");
    toast.className = `toast is-${tone}`;
    toast.textContent = String(message);
    stack.appendChild(toast);
    const dismiss = () => {
      if (!toast.isConnected) return;
      toast.classList.add("is-leaving");
      window.setTimeout(() => toast.remove(), 190);
    };
    const timer = window.setTimeout(dismiss, 4200);
    toast.addEventListener("click", () => {
      window.clearTimeout(timer);
      dismiss();
    });
  }

  // ---------------------------------------------------------------------------
  // Editor
  // ---------------------------------------------------------------------------

  function setupEditor() {
    const textarea = $("editor");
    if (window.CodeMirror) {
      const editor = window.CodeMirror.fromTextArea(textarea, {
        lineNumbers: true,
        mode: "text/x-c++src",
        theme: "material-darker",
        indentUnit: 4,
        tabSize: 4,
        indentWithTabs: false,
        matchBrackets: true,
        autoCloseBrackets: true,
        styleActiveLine: true,
        lineWrapping: false,
        hintOptions: {
          hint: completionHint,
          completeSingle: false,
          alignWithWord: true,
          closeOnUnfocus: true,
        },
        extraKeys: {
          "Ctrl-Enter": () => runSubmission("run"),
          "Cmd-Enter": () => runSubmission("run"),
          "Shift-Ctrl-Enter": () => runSubmission("submit"),
          "Shift-Cmd-Enter": () => runSubmission("submit"),
          "Ctrl-Space": () => showCompletion(),
          "Alt-/": () => showCompletion(),
          "Ctrl-/": "toggleComment",
          "Cmd-/": "toggleComment",
          Tab: (cm) => {
            if (cm.somethingSelected()) cm.indentSelection("add");
            else cm.replaceSelection("    ", "end");
          },
          "Shift-Tab": (cm) => cm.indentSelection("subtract"),
        },
      });
      editor.setSize("100%", "100%");
      editor.on("change", handleEditorChange);
      editor.on("inputRead", handleEditorInputRead);
      editor.on("blur", clearAutoCompleteTimer);
      const inputField = editor.getInputField();
      if (inputField) {
        inputField.addEventListener("compositionstart", () => {
          state.composing = true;
          clearAutoCompleteTimer();
          if (typeof editor.closeHint === "function") editor.closeHint();
        });
        inputField.addEventListener("compositionend", () => {
          state.composing = false;
        });
      }
      editor.on("cursorActivity", scheduleSignatureUpdate);
      editor.on("change", scheduleSignatureUpdate);
      editor.on("scroll", scheduleSignatureUpdate);
      editor.on("focus", scheduleSignatureUpdate);
      editor.on("blur", closeSignatureHelp);
      editor.on("startCompletion", scheduleSignatureUpdate);
      editor.on("endCompletion", scheduleSignatureUpdate);
      state.editor = editor;
      state.editorReady = true;
      window.addEventListener("resize", () => {
        editor.refresh();
        scheduleSignatureUpdate();
      });
      return;
    }

    // Very small fallback if the vendored editor failed to load.
    textarea.classList.add("plain-editor");
    const fallback = {
      getValue: () => textarea.value,
      setValue: (value) => {
        textarea.value = value;
        textarea.dispatchEvent(new Event("input", { bubbles: true }));
      },
      setOption: (name, value) => {
        if (name === "readOnly") textarea.readOnly = Boolean(value);
      },
      clearHistory: () => {},
      refresh: () => {},
      setSize: () => {},
    };
    state.editor = fallback;
    state.editorReady = true;
    textarea.addEventListener("input", handleEditorChange);
    showToast("CodeMirror failed to load; using a plain text editor.", "warn");
  }

  function setEditorContent(content) {
    if (!state.editor) return;
    clearAutoCompleteTimer();
    closeSignatureHelp();
    if (typeof state.editor.closeHint === "function") state.editor.closeHint();
    state.suppressDraftSave = true;
    try {
      state.editor.setValue(content);
      if (typeof state.editor.clearHistory === "function") state.editor.clearHistory();
    } finally {
      state.suppressDraftSave = false;
    }
    if (typeof state.editor.refresh === "function") state.editor.refresh();
  }

  function updateEditorStatus() {
    const language = state.detail && state.language
      ? state.detail.languages.find((item) => item.id === state.language)
      : null;
    $("editor-language").textContent = language ? language.label : "—";
    if (!language || !state.editor) {
      $("editor-dirty").textContent = "";
      return;
    }
    const isModified = state.editor.getValue() !== (language.starter ?? "");
    $("editor-dirty").textContent = isModified ? "Modified" : "Starter";
  }

  function saveDraftNow() {
    if (state.draftTimer) {
      window.clearTimeout(state.draftTimer);
      state.draftTimer = null;
    }
    if (!state.detail || !state.language || !state.editor) return;
    storageSet(STORAGE.drafts(state.detail.id, state.language), state.editor.getValue());
  }

  function handleEditorChange() {
    if (state.suppressDraftSave) return;
    updateEditorStatus();
    if (!state.detail || !state.language) return;
    if (state.draftTimer) window.clearTimeout(state.draftTimer);
    state.draftTimer = window.setTimeout(saveDraftNow, 300);
  }

  function refreshActionState() {
    const locked = Boolean(state.activeJob) || !state.detail || !state.language;
    $("history-btn").disabled = locked;
    $("run-btn").disabled = locked;
    $("submit-btn").disabled = locked;
    $("reset-btn").disabled = locked;
    if (state.editor && typeof state.editor.setOption === "function") {
      state.editor.setOption("readOnly", locked);
    }
    if (locked) {
      clearAutoCompleteTimer();
      closeSignatureHelp();
      if (state.editor && typeof state.editor.closeHint === "function") {
        state.editor.closeHint();
      }
    }
  }

  // ---------------------------------------------------------------------------
  // Autocomplete
  // ---------------------------------------------------------------------------

  const MAX_COMPLETIONS = 400;
  const COMPLETION_KIND_LABELS = {
    keyword: "keyword",
    api: "api",
    local: "local",
  };
  const COMPLETION_KIND_PRIORITY = {
    local: 0,
    api: 1,
    keyword: 2,
  };
  const staticCompletionCache = new Map();

  function renderCompletionItem(element, _data, item) {
    const name = document.createElement("span");
    name.className = "judge-hint-name";
    name.textContent = item.text;
    const kind = document.createElement("span");
    kind.className = "judge-hint-kind";
    kind.textContent = COMPLETION_KIND_LABELS[item.kind] || item.kind || "";
    element.appendChild(name);
    element.appendChild(kind);
  }

  function makeCompletionItem(text, kind) {
    return {
      text,
      kind,
      priority: COMPLETION_KIND_PRIORITY[kind] ?? 3,
      className: `judge-hint judge-hint-${kind}`,
      render: renderCompletionItem,
    };
  }

  function completionData() {
    return window.LeetGPUCompletions || { groups: {}, members: {} };
  }

  function completionGroupKeys(languageId) {
    if (languageId === "cuda") return ["cpp", "cuda"];
    if (languageId === "pytorch") return ["python", "pytorch"];
    if (languageId === "triton") return ["python", "triton"];
    return [];
  }

  function buildStaticCompletionItems(languageId) {
    const data = completionData();
    const groups = data.groups || {};
    const seen = new Set();
    const items = [];
    for (const groupKey of completionGroupKeys(languageId)) {
      const group = groups[groupKey];
      if (!group) continue;
      for (const kind of ["keyword", "api"]) {
        const names = Array.isArray(group[kind]) ? group[kind] : [];
        for (const name of names) {
          if (typeof name !== "string" || seen.has(name)) continue;
          seen.add(name);
          items.push(makeCompletionItem(name, kind));
        }
      }
    }
    return items;
  }

  function getStaticCompletionItems(languageId) {
    if (!staticCompletionCache.has(languageId)) {
      staticCompletionCache.set(languageId, buildStaticCompletionItems(languageId));
    }
    return staticCompletionCache.get(languageId);
  }

  function collectLocalIdentifiers(cm) {
    const words = new Set();
    if (!cm || typeof cm.getLineTokens !== "function") return words;
    const ignoredTokens = /(comment|string|number|meta|preprocessor|keyword|builtin|atom)/i;
    const wordPattern = /[A-Za-z_][A-Za-z0-9_]*/g;
    for (let line = 0; line < cm.lineCount(); line += 1) {
      let tokens;
      try {
        tokens = cm.getLineTokens(line);
      } catch (_error) {
        continue;
      }
      for (const token of tokens) {
        if (ignoredTokens.test(token.type || "")) continue;
        const matches = token.string.match(wordPattern);
        if (!matches) continue;
        for (const word of matches) {
          if (word === "_") continue;
          words.add(word);
        }
      }
    }
    return words;
  }

  function buildPythonAliasMap(source) {
    const aliasMap = { torch: "torch", triton: "triton", tl: "tl" };
    const patterns = [
      [/\bimport\s+torch\s+as\s+([A-Za-z_]\w*)/g, "torch"],
      [/\bimport\s+triton\.language\s+as\s+([A-Za-z_]\w*)/g, "tl"],
      [/\bimport\s+triton\s+as\s+([A-Za-z_]\w*)/g, "triton"],
    ];
    for (const [pattern, moduleId] of patterns) {
      let match;
      while ((match = pattern.exec(source)) !== null) {
        aliasMap[match[1]] = moduleId;
      }
    }
    return aliasMap;
  }

  function getMemberInfo(objectName, languageId, source) {
    const data = completionData();
    const members = data.members || {};
    let key = null;
    if (languageId === "cuda") {
      if (!["threadIdx", "blockIdx", "blockDim", "gridDim"].includes(objectName)) return null;
      key = objectName;
    } else {
      key = buildPythonAliasMap(source)[objectName];
    }
    if (!key || !Array.isArray(members[key])) return null;
    return { key, names: members[key] };
  }

  function isInCommentOrString(cm) {
    const cursor = cm.getCursor();
    const token = cm.getTokenAt(cursor, true);
    return /comment|string/.test(token.type || "");
  }

  function getCompletionRequest(cm) {
    if (!cm || !state.detail || !state.language || state.activeJob || state.composing) return null;
    if (typeof cm.getOption === "function" && cm.getOption("readOnly")) return null;
    if (isInCommentOrString(cm)) return null;
    const cursor = cm.getCursor();
    const before = cm.getLine(cursor.line).slice(0, cursor.ch);
    const dotMatch = /([A-Za-z_]\w*)\.\s*([A-Za-z_]\w*)?$/.exec(before);
    if (dotMatch) {
      const prefix = dotMatch[2] || "";
      const memberInfo = getMemberInfo(dotMatch[1], state.language, cm.getValue());
      if (!memberInfo) return null;
      return {
        mode: "member",
        prefix,
        line: cursor.line,
        from: cursor.ch - prefix.length,
        to: cursor.ch,
        memberNames: memberInfo.names,
      };
    }
    const wordMatch = /([A-Za-z_]\w*)$/.exec(before);
    const prefix = wordMatch ? wordMatch[1] : "";
    return {
      mode: "word",
      prefix,
      line: cursor.line,
      from: cursor.ch - prefix.length,
      to: cursor.ch,
    };
  }

  function compareCompletionText(a, b) {
    const aLower = a.toLowerCase();
    const bLower = b.toLowerCase();
    if (aLower < bLower) return -1;
    if (aLower > bLower) return 1;
    if (a < b) return -1;
    if (a > b) return 1;
    return 0;
  }

  function compareCompletionItems(a, b) {
    if (a.priority !== b.priority) return a.priority - b.priority;
    const byText = compareCompletionText(a.text, b.text);
    if (byText !== 0) return byText;
    return a.kind.localeCompare(b.kind);
  }

  function completionHint(cm) {
    const request = getCompletionRequest(cm);
    if (!request) return null;
    if (request.mode === "member") {
      const list = request.memberNames
        .filter(
          (name) =>
            name.startsWith(request.prefix) &&
            (request.prefix.length === 0 || name !== request.prefix)
        )
        .sort(compareCompletionText)
        .slice(0, MAX_COMPLETIONS)
        .map((name) => makeCompletionItem(name, "api"));
      if (!list.length) return null;
      return {
        list,
        from: CodeMirror.Pos(request.line, request.from),
        to: CodeMirror.Pos(request.line, request.to),
      };
    }

    const staticItems = getStaticCompletionItems(state.language);
    const staticNames = new Set(staticItems.map((item) => item.text));
    const prefix = request.prefix;
    const items = staticItems.filter(
      (item) =>
        item.text.startsWith(prefix) && (prefix.length === 0 || item.text !== prefix)
    );
    const seen = new Set(staticNames);
    for (const word of collectLocalIdentifiers(cm)) {
      if (
        seen.has(word) ||
        !word.startsWith(prefix) ||
        (prefix.length > 0 && word === prefix)
      ) {
        continue;
      }
      seen.add(word);
      items.push(makeCompletionItem(word, "local"));
    }
    items.sort(compareCompletionItems);
    if (!items.length) return null;
    return {
      list: items.slice(0, MAX_COMPLETIONS),
      from: CodeMirror.Pos(request.line, request.from),
      to: CodeMirror.Pos(request.line, request.to),
    };
  }

  function clearAutoCompleteTimer() {
    if (state.autocompleteTimer) {
      window.clearTimeout(state.autocompleteTimer);
      state.autocompleteTimer = null;
    }
  }

  function showCompletion() {
    const cm = state.editor;
    if (!cm || typeof cm.showHint !== "function") return;
    if (cm.state.completionActive) {
      if (cm.state.completionActive.widget) return;
      if (typeof cm.closeHint !== "function") return;
      cm.closeHint();
    }
    clearAutoCompleteTimer();
    const hint = completionHint(cm);
    if (!hint || !hint.list || !hint.list.length) return;
    cm.showHint();
  }

  function handleEditorInputRead(cm, change) {
    clearAutoCompleteTimer();
    if (!cm || state.composing || state.activeJob) return;
    if (cm.state.completionActive) return;
    if (!change || !Array.isArray(change.text) || !change.text.length) return;
    const origin = change.origin || "";
    if (origin && origin !== "+input" && origin !== "input") return;
    const inserted = change.text.join("");
    if (!inserted) return;
    if (!/[\w.]/.test(inserted.charAt(inserted.length - 1))) return;

    state.autocompleteTimer = window.setTimeout(() => {
      state.autocompleteTimer = null;
      if (!cm || state.editor !== cm || state.composing || state.activeJob) return;
      if (typeof cm.hasFocus === "function" && !cm.hasFocus()) return;
      if (cm.state.completionActive) return;
      const request = getCompletionRequest(cm);
      if (!request) return;
      if (request.mode !== "member" && request.prefix.length < 2) return;
      showCompletion();
    }, 180);
  }

  // ---------------------------------------------------------------------------
  // Signature help
  // ---------------------------------------------------------------------------

  const SIGNATURE_SCAN_LINES = 120;

  function signatureData() {
    const data = completionData();
    return data.signatures || {};
  }

  function resolveSignatureTarget(rawName, languageId, source) {
    if (languageId !== "pytorch" && languageId !== "triton") return null;
    const parts = rawName.split(".");
    if (parts.length < 2) return null;
    const head = buildPythonAliasMap(source)[parts[0]];
    if (!head) return null;
    const canonical = [head, ...parts.slice(1)].join(".");
    if (!canonical.startsWith("torch.")) {
      if (languageId !== "triton") return null;
      if (!canonical.startsWith("triton.") && !canonical.startsWith("tl.")) {
        return null;
      }
    }
    return signatureData()[canonical] ? canonical : null;
  }

  function findSignatureCall(cm) {
    if (
      !cm ||
      typeof cm.getLineTokens !== "function" ||
      (state.language !== "pytorch" && state.language !== "triton") ||
      !state.detail ||
      state.activeJob
    ) {
      return null;
    }
    const cursor = cm.getCursor();
    const source = cm.getValue();
    const minLine = Math.max(0, cursor.line - SIGNATURE_SCAN_LINES);
    let depth = 0;
    for (let line = cursor.line; line >= minLine; line -= 1) {
      const lineText = cm.getLine(line);
      const tokens = cm.getLineTokens(line, true);
      const maxCh = line === cursor.line ? cursor.ch : lineText.length;
      for (let tokenIndex = tokens.length - 1; tokenIndex >= 0; tokenIndex -= 1) {
        const token = tokens[tokenIndex];
        if (token.start >= maxCh) continue;
        if (/(comment|string)/i.test(token.type || "")) continue;
        const end = Math.min(token.end, maxCh);
        for (let ch = end - 1; ch >= token.start; ch -= 1) {
          const character = lineText.charAt(ch);
          if (character === ")") {
            depth += 1;
          } else if (character === "(") {
            if (depth > 0) {
              depth -= 1;
            } else {
              const before = lineText.slice(0, ch);
              const match = /([A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*)\s*$/.exec(before);
              if (!match) continue;
              const rawName = match[1].replace(/\s+/g, "");
              const target = resolveSignatureTarget(rawName, state.language, source);
              if (target) return { target, line, ch };
            }
          }
        }
      }
    }
    return null;
  }

  function parseSignatureArguments(text) {
    let depth = 0;
    let commaCount = 0;
    let segmentStart = 0;
    let quote = null;
    let escaped = false;
    let inComment = false;
    for (let index = 0; index < text.length; index += 1) {
      const character = text.charAt(index);
      if (inComment) {
        if (character === "\n") inComment = false;
        continue;
      }
      if (quote) {
        if (escaped) {
          escaped = false;
          continue;
        }
        if (character === "\\") {
          escaped = true;
          continue;
        }
        if (text.startsWith(quote, index)) {
          index += quote.length - 1;
          quote = null;
        }
        continue;
      }
      if (character === "#") {
        inComment = true;
        continue;
      }
      if (character === '"' || character === "'") {
        const triple = character.repeat(3);
        if (text.startsWith(triple, index)) {
          quote = triple;
          index += 2;
        } else {
          quote = character;
        }
        continue;
      }
      if (character === "(" || character === "[" || character === "{") {
        depth += 1;
        continue;
      }
      if (character === ")" || character === "]" || character === "}") {
        depth = Math.max(0, depth - 1);
        continue;
      }
      if (character === "," && depth === 0) {
        commaCount += 1;
        segmentStart = index + 1;
      }
    }
    const segment = text.slice(segmentStart);
    const keywordMatch = /^\s*([A-Za-z_]\w*)\s*=(?!=)/.exec(segment);
    return {
      commaCount,
      keyword: keywordMatch ? keywordMatch[1] : null,
    };
  }

  function signatureActiveParameter(entry, argumentState) {
    const params = Array.isArray(entry.params) ? entry.params : [];
    if (argumentState.keyword) {
      const index = params.findIndex((param) => param.name === argumentState.keyword);
      return index >= 0 ? index : null;
    }
    const positionalIndices = [];
    let varargsIndex = null;
    params.forEach((param, index) => {
      if (param.kind === "positional" || param.kind === "positional_only") {
        positionalIndices.push(index);
      } else if (param.kind === "varargs") {
        varargsIndex = index;
      }
    });
    if (argumentState.commaCount < positionalIndices.length) {
      return positionalIndices[argumentState.commaCount];
    }
    return varargsIndex;
  }

  function signatureParameterTokens(entry) {
    const params = Array.isArray(entry.params) ? entry.params : [];
    const tokens = [];
    let hasVarargs = false;
    let addedKeywordStar = false;
    params.forEach((param, index) => {
      if (param.kind === "positional_only") {
        tokens.push({ type: "param", param, index });
        const next = params[index + 1];
        if (!next || next.kind !== "positional_only") {
          tokens.push({ type: "marker", text: "/" });
        }
      } else if (param.kind === "positional") {
        tokens.push({ type: "param", param, index });
      } else if (param.kind === "varargs") {
        hasVarargs = true;
        tokens.push({ type: "param", param, index });
      } else if (param.kind === "keyword_only") {
        if (!hasVarargs && !addedKeywordStar) {
          tokens.push({ type: "marker", text: "*" });
          addedKeywordStar = true;
        }
        tokens.push({ type: "param", param, index });
      } else {
        tokens.push({ type: "param", param, index });
      }
    });
    return tokens;
  }

  function createSignatureLine(target, entry, activeIndex) {
    const line = document.createElement("div");
    line.className = "signature-help-line";
    const functionName = document.createElement("span");
    functionName.className = "sig-fn";
    functionName.textContent = target;
    line.appendChild(functionName);
    line.appendChild(document.createTextNode("("));
    const tokens = signatureParameterTokens(entry);
    tokens.forEach((token, tokenIndex) => {
      if (tokenIndex > 0) line.appendChild(document.createTextNode(", "));
      if (token.type === "marker") {
        const marker = document.createElement("span");
        marker.className = "sig-marker";
        marker.textContent = token.text;
        line.appendChild(marker);
        return;
      }
      const param = token.param;
      const span = document.createElement("span");
      span.className =
        "sig-param" + (token.index === activeIndex ? " is-active" : "");
      let prefix = "";
      if (param.kind === "varargs") prefix = "*";
      else if (param.kind === "varkw") prefix = "**";
      const name = document.createElement("span");
      name.className = "sig-param-name";
      name.textContent = prefix + param.name;
      span.appendChild(name);
      if (param.default !== null && param.default !== undefined) {
        const defaultValue = document.createElement("span");
        defaultValue.className = "sig-param-default";
        defaultValue.textContent = "=" + param.default;
        span.appendChild(defaultValue);
      }
      line.appendChild(span);
    });
    line.appendChild(document.createTextNode(")"));
    if (entry.return) {
      const returnType = document.createElement("span");
      returnType.className = "sig-return";
      returnType.textContent = " -> " + entry.return;
      line.appendChild(returnType);
    }
    return line;
  }

  function positionSignatureHelp(cm) {
    const panel = $("signature-help");
    if (!panel) return false;
    const coords = cm.cursorCoords(cm.getCursor(), "window");
    if (coords.bottom < 0 || coords.top > window.innerHeight) return false;
    const margin = 8;
    const gap = 6;
    const width = panel.offsetWidth;
    const height = panel.offsetHeight;
    let top = coords.top - height - gap;
    if (top < margin) {
      if (cm.state.completionActive) return false;
      top = coords.bottom + gap;
      if (top + height > window.innerHeight - margin) {
        top = Math.max(margin, window.innerHeight - height - margin);
      }
    }
    let left = coords.left;
    if (left + width > window.innerWidth - margin) {
      left = window.innerWidth - width - margin;
    }
    if (left < margin) left = margin;
    panel.style.left = `${Math.round(left)}px`;
    panel.style.top = `${Math.round(top)}px`;
    return true;
  }

  function hideSignatureHelp() {
    const panel = $("signature-help");
    if (!panel) return;
    panel.hidden = true;
    panel.innerHTML = "";
  }

  function cancelSignatureUpdate() {
    if (state.signatureTimer) {
      window.clearTimeout(state.signatureTimer);
      state.signatureTimer = null;
    }
  }

  function closeSignatureHelp() {
    cancelSignatureUpdate();
    hideSignatureHelp();
  }

  function updateSignatureHelp() {
    const panel = $("signature-help");
    if (!panel) return;
    const cm = state.editor;
    if (
      !cm ||
      state.activeJob ||
      !state.detail ||
      !state.language ||
      (typeof cm.hasFocus === "function" && !cm.hasFocus())
    ) {
      hideSignatureHelp();
      return;
    }
    if (state.language !== "pytorch" && state.language !== "triton") {
      hideSignatureHelp();
      return;
    }
    const call = findSignatureCall(cm);
    if (!call) {
      hideSignatureHelp();
      return;
    }
    const entry = signatureData()[call.target];
    if (!entry) {
      hideSignatureHelp();
      return;
    }
    const cursor = cm.getCursor();
    const argumentText = cm.getRange(
      { line: call.line, ch: call.ch + 1 },
      cursor
    );
    const argumentState = parseSignatureArguments(argumentText);
    const activeIndex = signatureActiveParameter(entry, argumentState);
    panel.innerHTML = "";
    panel.appendChild(createSignatureLine(call.target, entry, activeIndex));
    if (entry.doc) {
      const doc = document.createElement("div");
      doc.className = "signature-help-doc";
      doc.textContent = entry.doc;
      panel.appendChild(doc);
    }
    panel.hidden = false;
    if (!positionSignatureHelp(cm)) hideSignatureHelp();
  }

  function scheduleSignatureUpdate() {
    cancelSignatureUpdate();
    state.signatureTimer = window.setTimeout(() => {
      state.signatureTimer = null;
      updateSignatureHelp();
    }, 35);
  }

  // ---------------------------------------------------------------------------
  // Sidebar and environment
  // ---------------------------------------------------------------------------

  function loadSolved() {
    state.solved = new Set();
    try {
      const parsed = JSON.parse(storageGet(STORAGE.solved) || "[]");
      if (Array.isArray(parsed)) {
        for (const value of parsed) {
          const id = Number(value);
          if (Number.isInteger(id)) state.solved.add(id);
        }
      }
    } catch (_error) {
      state.solved = new Set();
    }
  }

  function markSolved(challengeId) {
    const id = Number(challengeId);
    if (!Number.isInteger(id) || state.solved.has(id)) return;
    state.solved.add(id);
    storageSet(STORAGE.solved, JSON.stringify([...state.solved]));
    const item = $("challenge-list").querySelector(`.challenge-item[data-id="${id}"]`);
    if (item && !item.querySelector(".challenge-item-check")) {
      const check = document.createElement("span");
      check.className = "challenge-item-check";
      check.innerHTML = ICONS.check;
      item.appendChild(check);
    }
  }

  function renderSidebar() {
    const list = $("challenge-list");
    const query = $("challenge-search").value.trim().toLowerCase();
    const tokens = query.split(/\s+/).filter(Boolean);
    const filtered = state.challenges.filter((challenge) => {
      if (!tokens.length) return true;
      const haystack =
        `${challenge.number} ${challenge.slug} ${challenge.name} ${challenge.difficulty}`.toLowerCase();
      return tokens.every((token) => haystack.includes(token));
    });

    $("challenge-count").textContent = query
      ? `${filtered.length}/${state.challenges.length}`
      : String(state.challenges.length);

    if (!filtered.length) {
      list.innerHTML = '<div class="list-empty">No challenges match this search.</div>';
      return;
    }

    const sections = [];
    for (const difficulty of DIFFICULTIES) {
      const group = filtered.filter((challenge) => challenge.difficulty === difficulty);
      if (!group.length) continue;
      const items = group
        .map((challenge) => {
          const isActive = Number(state.selectedId) === challenge.id;
          const isSolved = state.solved.has(challenge.id);
          return `<button
            type="button"
            class="challenge-item ${isActive ? "is-active" : ""} ${state.sidebarLocked ? "is-locked" : ""}"
            data-id="${challenge.id}"
            ${isActive ? 'aria-current="true"' : ""}
            title="${escapeHtml(challenge.name)}"
          >
            <span class="challenge-item-number">#${challenge.number}</span>
            <span class="challenge-item-title">${escapeHtml(challenge.name)}</span>
            ${isSolved ? `<span class="challenge-item-check">${ICONS.check}</span>` : ""}
          </button>`;
        })
        .join("");
      sections.push(`<section class="challenge-group">
        <div class="group-heading">
          <span class="group-dot ${difficulty}"></span>
          ${difficultyLabel(difficulty)}
          <span class="group-count">${group.length}</span>
        </div>
        ${items}
      </section>`);
    }
    list.innerHTML = sections.join("");
  }

  function markSelectedInSidebar() {
    const items = $("challenge-list").querySelectorAll(".challenge-item");
    for (const item of items) {
      const active = Number(item.dataset.id) === Number(state.selectedId);
      item.classList.toggle("is-active", active);
      if (active) item.setAttribute("aria-current", "true");
      else item.removeAttribute("aria-current");
    }
  }

  function setSidebarLocked(locked) {
    state.sidebarLocked = Boolean(locked);
    const items = $("challenge-list").querySelectorAll(".challenge-item");
    for (const item of items) item.classList.toggle("is-locked", locked);
  }

  function openSidebar() {
    $("sidebar").classList.add("is-open");
    $("sidebar-scrim").classList.add("is-visible");
    $("sidebar-toggle").setAttribute("aria-expanded", "true");
  }

  function closeSidebar() {
    $("sidebar").classList.remove("is-open");
    $("sidebar-scrim").classList.remove("is-visible");
    $("sidebar-toggle").setAttribute("aria-expanded", "false");
  }

  function renderEnvironment(meta) {
    const environment = meta.environment || {};
    const gpu = environment.gpu || {};
    const pills = [];
    if (gpu.name) {
      const details = [gpu.name, gpu.memory, gpu.compute_capability ? `sm_${String(gpu.compute_capability).replace(".", "")}` : null]
        .filter(Boolean)
        .join(" · ");
      pills.push({
        text: gpu.name,
        title: details,
        extraClass: "env-pill-gpu",
      });
    } else {
      pills.push({ text: "No GPU detected", title: "nvidia-smi and torch did not report a CUDA device." });
    }

    const cudaVersion = environment.cuda_toolkit || environment.torch_cuda;
    if (cudaVersion) {
      pills.push({
        text: `CUDA ${cudaVersion}`,
        title: environment.cuda_toolkit
          ? `CUDA toolkit ${environment.cuda_toolkit}${environment.torch_cuda ? ` · PyTorch CUDA runtime ${environment.torch_cuda}` : ""}`
          : `PyTorch CUDA runtime ${environment.torch_cuda}`,
      });
    }
    if (environment.torch) {
      const shortVersion = String(environment.torch).split("+")[0];
      pills.push({
        text: `PyTorch ${shortVersion}`,
        title: `PyTorch ${environment.torch}${environment.triton ? ` · Triton ${environment.triton}` : ""}`,
      });
    }
    if (environment.triton) {
      pills.push({
        text: `Triton ${environment.triton}`,
        title: `Triton ${environment.triton}`,
      });
    }

    $("env-pills").innerHTML = pills
      .map(
        (pill) =>
          `<span class="env-pill ${pill.extraClass || ""}" title="${escapeHtml(pill.title || pill.text)}">${escapeHtml(pill.text)}</span>`
      )
      .join("");

    const available = (meta.languages || [])
      .filter((language) => language.local_supported && language.available)
      .map((language) => language.id);
    const required = ["cuda", "pytorch", "triton"];
    const allReady = required.every((id) => available.includes(id));
    const status = $("judge-status");
    const statusText = $("judge-status-text");
    if (!environment.probe_ok || !available.length) {
      status.classList.add("is-limited");
      statusText.textContent = "Setup incomplete";
      status.title =
        environment.probe_error ||
        "The local judge could not find a usable CUDA, PyTorch, or Triton runtime.";
    } else if (!allReady) {
      status.classList.add("is-limited");
      statusText.textContent = `${available.length}/${required.length} runtimes ready`;
      status.title = `Available: ${available.join(", ")}`;
    } else {
      status.classList.remove("is-limited");
      statusText.textContent = "GPU ready";
      status.title = gpu.name
        ? `${gpu.name}${gpu.memory ? ` · ${gpu.memory}` : ""}`
        : "Local GPU is ready";
    }
  }

  // ---------------------------------------------------------------------------
  // Problem statement and challenge selection
  // ---------------------------------------------------------------------------

  function showProblemMessage(title, message, icon = ICONS.chip) {
    const empty = $("problem-empty");
    empty.hidden = false;
    $("problem-inner").hidden = true;
    empty.innerHTML = `<div class="empty-icon">${icon}</div><h2></h2><p></p>`;
    empty.querySelector("h2").textContent = title;
    empty.querySelector("p").textContent = message;
    const content = document.querySelector(".problem-content");
    if (content) content.scrollTop = 0;
  }

  function updateDocumentTitle() {
    document.title = state.detail ? `${state.detail.name} · LeetGPU Local` : "LeetGPU Local";
  }

  function renderMath(container) {
    if (typeof window.renderMathInElement !== "function") return;
    try {
      window.renderMathInElement(container, {
        delimiters: [
          { left: "$$", right: "$$", display: true },
          { left: "\\[", right: "\\]", display: true },
          { left: "\\(", right: "\\)", display: false },
        ],
        throwOnError: false,
        strict: "ignore",
      });
    } catch (error) {
      console.warn("Math rendering failed", error);
    }
  }

  function renderProblem(detail) {
    $("problem-empty").hidden = true;
    $("problem-inner").hidden = false;
    $("problem-eyebrow").textContent = `Challenge #${detail.number} · ${difficultyLabel(detail.difficulty)}`;
    $("problem-title").textContent = detail.name;
    const badge = $("problem-difficulty");
    badge.className = `difficulty-badge ${detail.difficulty}`;
    badge.textContent = difficultyLabel(detail.difficulty);

    const meta = [];
    if (detail.atol !== null && detail.atol !== undefined) {
      meta.push(`atol ${formatTolerance(detail.atol)}`);
    }
    if (detail.rtol !== null && detail.rtol !== undefined) {
      meta.push(`rtol ${formatTolerance(detail.rtol)}`);
    }
    if (detail.num_gpus) {
      meta.push(`${detail.num_gpus} GPU${detail.num_gpus === 1 ? "" : "s"}`);
    }
    if (detail.access_tier) {
      meta.push(String(detail.access_tier));
    }
    const metaHtml = meta
      .map((item) => `<span class="meta-pill">${escapeHtml(item)}</span>`)
      .join("");
    $("problem-meta").innerHTML = metaHtml;

    const description = $("description");
    description.innerHTML = detail.description_html || "<p>No problem statement is available.</p>";
    renderMath(description);
    const content = document.querySelector(".problem-content");
    if (content) content.scrollTop = 0;
    updateDocumentTitle();
  }

  function renderLanguageTabs(detail) {
    const container = $("language-tabs");
    container.innerHTML = "";
    for (const language of detail.languages) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "lang-tab";
      button.dataset.language = language.id;
      button.dataset.available = language.available ? "true" : "false";
      button.setAttribute("role", "tab");
      button.setAttribute("aria-selected", "false");
      button.textContent = language.label;
      button.disabled = !language.available;
      button.title = language.available
        ? `Use ${language.label}`
        : language.reason || `${language.label} is not available`;
      container.appendChild(button);
    }
  }

  function updateLanguageTabs() {
    const buttons = $("language-tabs").querySelectorAll(".lang-tab");
    for (const button of buttons) {
      const active = button.dataset.language === state.language;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    }
  }

  function getPreferredLanguage(detail) {
    const available = detail.languages.filter((language) => language.available);
    if (!available.length) return null;
    const preferred = state.preferredLanguage || storageGet(STORAGE.preferredLanguage);
    if (preferred && available.some((language) => language.id === preferred)) {
      return preferred;
    }
    return detail.default_language || available[0].id;
  }

  function selectLanguage(languageId, options = {}) {
    if (state.activeJob) {
      showToast("Wait for the current run to finish before switching languages.", "warn");
      return;
    }
    if (!state.detail) return;
    if (state.language === languageId) return;
    const language = state.detail.languages.find((item) => item.id === languageId);
    if (!language) return;
    if (!language.available) {
      showToast(language.reason || `${language.label} is not available.`, "warn");
      return;
    }
    if (state.language) saveDraftNow();
    state.language = languageId;
    state.preferredLanguage = languageId;
    storageSet(STORAGE.preferredLanguage, languageId);

    const codeOverride =
      options && Object.prototype.hasOwnProperty.call(options, "code");
    const savedCode = storageGet(STORAGE.drafts(state.detail.id, languageId));
    const code = codeOverride
      ? String(options.code ?? "")
      : savedCode !== null
        ? savedCode
        : language.starter ?? "";
    if (state.editor && typeof state.editor.setOption === "function") {
      state.editor.setOption("mode", language.editor_mode || "text/plain");
    }
    setEditorContent(code);
    updateLanguageTabs();
    updateEditorStatus();
    if (codeOverride) saveDraftNow();
    refreshActionState();
    clearResult();
  }

  function parseHashChallenge() {
    const match = /challenge=(\d+)/.exec(window.location.hash || "");
    if (!match) return null;
    const id = Number(match[1]);
    return state.challengeById.has(id) ? id : null;
  }

  function getLastChallenge() {
    const id = Number(storageGet(STORAGE.lastChallenge));
    return state.challengeById.has(id) ? id : null;
  }

  async function selectChallenge(challengeId, options = {}) {
    const id = Number(challengeId);
    const challenge = state.challengeById.get(id);
    if (!challenge) return;
    if (state.activeJob) {
      showToast("Wait for the current run to finish before switching challenges.", "warn");
      return;
    }
    if (!options.force && state.detail && Number(state.selectedId) === id) return;

    if (state.history.open) closeHistory();
    saveDraftNow();
    closeSidebar();
    if (state.detailAbort) state.detailAbort.abort();
    const controller = new AbortController();
    state.detailAbort = controller;
    const token = ++state.selectionToken;
    state.selectedId = id;
    state.detail = null;
    state.language = null;
    state.runningJobId = null;
    storageSet(STORAGE.lastChallenge, String(id));
    if (options.updateHash !== false) {
      window.history.replaceState(null, "", `#challenge=${id}`);
    }
    markSelectedInSidebar();
    clearResult();
    refreshActionState();
    setEditorContent("");
    $("language-tabs").innerHTML = "";
    updateEditorStatus();
    showProblemMessage("Loading challenge…", `Fetching “${challenge.name}”.`, ICONS.chip);
    document.title = "Loading… · LeetGPU Local";

    let detail;
    try {
      detail = state.detailCache.get(id);
      if (!detail) {
        detail = await api(`/api/challenges/${id}`, { signal: controller.signal });
        state.detailCache.set(id, detail);
      }
    } catch (error) {
      if (error.name === "AbortError" || token !== state.selectionToken) return;
      showProblemMessage(
        "Could not load challenge",
        error.message || "The challenge files could not be loaded.",
        ICONS.alert
      );
      showToast(`Could not load challenge: ${error.message}`, "error");
      updateDocumentTitle();
      updateEditorStatus();
      refreshActionState();
      return;
    }
    if (token !== state.selectionToken) return;

    state.detail = detail;
    renderProblem(detail);
    renderLanguageTabs(detail);
    const preferredLanguage = getPreferredLanguage(detail);
    if (preferredLanguage) {
      selectLanguage(preferredLanguage);
    } else {
      updateEditorStatus();
      refreshActionState();
      showToast(`No supported language is available for ${detail.name}.`, "warn");
    }
  }

  // ---------------------------------------------------------------------------
  // Results
  // ---------------------------------------------------------------------------

  function clearResult() {
    state.result = null;
    state.resultTab = null;
    state.runningJobId = null;
    const finalElement = $("result-final");
    finalElement.hidden = true;
    finalElement.innerHTML = "";
    const runningElement = $("result-running");
    runningElement.hidden = true;
    runningElement.innerHTML = "";
    $("result-empty").hidden = false;
  }

  function getPresentation(job) {
    const base = VERDICT_META[job.verdict] || VERDICT_META.internal_error;
    const functional = job.functional;
    const total = functional && Number.isFinite(functional.total) ? functional.total : 0;
    const passed = functional && Number.isFinite(functional.passed) ? functional.passed : 0;
    let label = base.label;
    let subtitle = base.subtitle;

    if (job.verdict === "accepted") {
      if (job.mode === "run") {
        label = "Tests Passed";
        subtitle = total
          ? `All ${total} correctness tests passed. Submit to benchmark performance.`
          : "All correctness tests passed.";
      } else {
        subtitle = total
          ? `All ${total} correctness tests passed.`
          : "All correctness tests passed.";
        if (job.performance) {
          subtitle += ` Median runtime ${formatMs(job.performance.median_ms)}.`;
        }
      }
    } else if (job.verdict === "wrong_answer") {
      subtitle = total
        ? `${passed} of ${total} correctness tests passed.`
        : base.subtitle;
    }
    return { ...base, label, subtitle };
  }

  function resultTabsFor(job) {
    const tabs = [];
    const functional = job.functional;
    tabs.push({
      id: "tests",
      label: "Tests",
      count:
        functional && functional.total
          ? `${functional.passed}/${functional.total}`
          : null,
    });
    if (job.performance) tabs.push({ id: "performance", label: "Performance", count: null });
    tabs.push({ id: "output", label: "Output", count: null });
    return tabs;
  }

  function defaultResultTab(job) {
    if (job.verdict === "compile_error" || job.verdict === "internal_error") return "output";
    const tests = job.functional && Array.isArray(job.functional.tests) ? job.functional.tests : [];
    if (
      ["runtime_error", "time_limit_exceeded", "out_of_memory"].includes(job.verdict) &&
      tests.length === 0
    ) {
      return "output";
    }
    return "tests";
  }

  function summaryStat(label, value) {
    return `<div class="summary-stat"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`;
  }

  function renderFinal(job) {
    state.result = job;
    state.runningJobId = null;
    const presentation = getPresentation(job);
    const tabs = resultTabsFor(job);
    state.resultTab = defaultResultTab(job);
    if (!tabs.some((tab) => tab.id === state.resultTab)) state.resultTab = tabs[0].id;

    const functional = job.functional;
    const testsValue =
      functional && functional.total
        ? `${functional.passed} / ${functional.total}`
        : "—";
    const medianValue = job.performance ? formatMs(job.performance.median_ms) : "—";
    const compileValue =
      job.compile && job.compile.duration_ms !== null && job.compile.duration_ms !== undefined
        ? formatMs(job.compile.duration_ms)
        : "—";
    const totalValue = job.elapsed_ms !== null && job.elapsed_ms !== undefined
      ? formatMs(job.elapsed_ms)
      : "—";
    const language =
      (state.detail &&
        state.detail.languages.find((item) => item.id === job.language)?.label) ||
      String(job.language || "").toUpperCase();
    const kicker = `${job.mode === "submit" ? "Submission" : "Run"} · ${language}`;
    const failureBanner =
      job.verdict !== "accepted" && job.error
        ? `<div class="failure-banner">${escapeHtml(job.error)}</div>`
        : "";
    const stats =
      summaryStat("Tests passed", testsValue) +
      summaryStat("Median", medianValue) +
      summaryStat("Compile", compileValue) +
      summaryStat("Total", totalValue);
    const tabsHtml = tabs
      .map((tab) => {
        const active = tab.id === state.resultTab;
        return `<button
          type="button"
          class="result-tab ${active ? "is-active" : ""}"
          role="tab"
          data-tab="${tab.id}"
          aria-selected="${active ? "true" : "false"}"
        >${escapeHtml(tab.label)}${tab.count ? `<span class="tab-count">${escapeHtml(tab.count)}</span>` : ""}</button>`;
      })
      .join("");

    $("result-empty").hidden = true;
    $("result-running").hidden = true;
    const finalElement = $("result-final");
    finalElement.hidden = false;
    finalElement.innerHTML = `
      <div class="result-summary verdict-${presentation.tone}">
        <div class="verdict-icon">${ICONS[presentation.icon]}</div>
        <div class="verdict-copy">
          <div class="verdict-kicker">${escapeHtml(kicker)}</div>
          <div class="verdict-title-line">
            <h2>${escapeHtml(presentation.label)}</h2>
            <span class="verdict-chip">${escapeHtml(job.mode === "submit" ? "Submit" : "Run")}</span>
          </div>
          <p class="verdict-subtitle">${escapeHtml(presentation.subtitle)}</p>
          <div class="summary-stats">${stats}</div>
        </div>
      </div>
      ${failureBanner}
      <div class="result-tabs" role="tablist">${tabsHtml}</div>
      <div class="result-body" id="result-body"></div>
    `;
    renderResultTab();
  }

  function renderResultTab() {
    const job = state.result;
    if (!job) return;
    const tabs = resultTabsFor(job);
    const current = tabs.find((tab) => tab.id === state.resultTab) || tabs[0];
    state.resultTab = current.id;
    const finalElement = $("result-final");
    finalElement.querySelectorAll(".result-tab").forEach((button) => {
      const active = button.dataset.tab === current.id;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
    const body = $("result-body");
    if (!body) return;
    if (current.id === "tests") body.innerHTML = renderTestsTab(job);
    else if (current.id === "performance") body.innerHTML = renderPerformanceTab(job);
    else body.innerHTML = renderOutputTab(job);
    body.scrollTop = 0;
  }

  function renderTestsTab(job) {
    const functional = job.functional || { passed: 0, total: 0, tests: [] };
    const tests = Array.isArray(functional.tests) ? functional.tests : [];
    const total = Number(functional.total) || 0;
    if (!tests.length) {
      return '<div class="empty-inline">No correctness tests were run.</div>';
    }
    const rows = tests
      .map((entry) => {
        const index = Number(entry.index) || 0;
        const label = entry.label || (index === 0 ? "Example" : `Test ${index}`);
        const skipped = Boolean(entry.skipped);
        const passed = Boolean(entry.passed);
        const rowClass = skipped ? "is-skipped" : passed ? "is-pass" : "is-fail";
        const icon = skipped ? ICONS.minus : passed ? ICONS.check : ICONS.x;
        const details = entry.details
          ? `<div class="test-details">${escapeHtml(entry.details)}</div>`
          : "";
        const error =
          !passed && entry.error
            ? `<div class="test-error">${escapeHtml(entry.error)}</div>`
            : "";
        const metrics = [];
        if (entry.duration_ms !== null && entry.duration_ms !== undefined) {
          metrics.push(`<span>${escapeHtml(formatMs(entry.duration_ms))}</span>`);
        }
        if (
          entry.max_abs_error !== null &&
          entry.max_abs_error !== undefined &&
          (entry.max_abs_error > 0 || !passed)
        ) {
          metrics.push(
            `<span title="Maximum absolute error">Δ ${escapeHtml(formatError(entry.max_abs_error))}</span>`
          );
        }
        return `<div class="test-row ${rowClass}">
          <span class="test-status">${icon}</span>
          <div class="test-main">
            <div class="test-label-line">
              <span class="test-label">${escapeHtml(label)}</span>
              <span class="test-kind">${index === 0 ? "example" : "functional"}</span>
            </div>
            ${details}
            ${error}
          </div>
          <div class="test-metrics">${metrics.join("")}</div>
        </div>`;
      })
      .join("");
    const partialNote =
      functional.partial && tests.length < total ? " · partial results" : "";
    return `
      <div class="tests-headline">
        <strong>${escapeHtml(`${functional.passed} of ${total} tests passed`)}</strong>
        <span>${escapeHtml(`${job.mode === "run" ? "Correctness run" : "Correctness tests"}${partialNote}`)}</span>
      </div>
      <div class="test-list">${rows}</div>
    `;
  }

  function renderPerformanceTab(job) {
    const performance = job.performance;
    if (!performance) {
      return '<div class="empty-inline">Performance was not measured for this run.</div>';
    }
    const timings = Array.isArray(performance.timings_ms) ? performance.timings_ms : [];
    const maximum = timings.length ? Math.max(...timings) : 0;
    const bars = timings
      .map((value, index) => {
        const height = maximum > 0 ? Math.max(3, Math.round((Number(value) / maximum) * 100)) : 3;
        return `<div class="perf-bar" style="height:${height}%" title="Run ${index + 1}: ${escapeHtml(formatMs(value))}"></div>`;
      })
      .join("");
    const metaParts = [
      `${performance.warmups} warmup${performance.warmups === 1 ? "" : "s"}`,
      `${performance.runs} timed run${performance.runs === 1 ? "" : "s"}`,
    ];
    if (performance.l2_flush_mb) metaParts.push(`L2 flush ${performance.l2_flush_mb} MB`);
    const chart =
      timings.length > 0
        ? `<div class="perf-chart-card">
            <div class="perf-chart-title">
              <span>Run-by-run timing</span>
              <span>${timings.length} samples</span>
            </div>
            <div class="perf-chart" role="img" aria-label="Bar chart of individual run timings">${bars}</div>
            <div class="perf-axis"><span>1</span><span>${timings.length}</span></div>
          </div>`
        : "";
    return `
      <div class="perf-top">
        <div>
          <div class="perf-top-label">Median kernel time</div>
          <div class="perf-value">${escapeHtml(
            Number.isFinite(Number(performance.median_ms))
              ? Number(performance.median_ms).toFixed(3)
              : "—"
          )}<small>ms</small></div>
        </div>
        <div class="perf-meta">${escapeHtml(metaParts.join(" · "))}</div>
      </div>
      <div class="perf-grid">
        <div class="perf-card"><span>Minimum</span><strong>${escapeHtml(formatMs(performance.min_ms))}</strong></div>
        <div class="perf-card"><span>Mean</span><strong>${escapeHtml(formatMs(performance.mean_ms))}</strong></div>
        <div class="perf-card"><span>Maximum</span><strong>${escapeHtml(formatMs(performance.max_ms))}</strong></div>
      </div>
      ${chart}
      <p class="perf-note">Each timed run restores output buffers and flushes L2 before the timer. Compilation, test generation, and warmup are excluded from the median.</p>
    `;
  }

  function renderOutputTab(job) {
    const sections = [];
    if (job.compile && job.compile.log) {
      sections.push(`<div class="console-section">
        <div class="console-title">Compilation</div>
        <pre class="console">${escapeHtml(job.compile.log)}</pre>
      </div>`);
    }
    if (job.logs) {
      sections.push(`<div class="console-section">
        <div class="console-title">Runtime output</div>
        <pre class="console">${escapeHtml(job.logs)}</pre>
      </div>`);
    }
    if (!sections.length) {
      return '<div class="empty-inline">No compiler or runtime output was produced.</div>';
    }
    return sections.join("");
  }

  function createRunningPanel(job) {
    const benchmarkStep =
      job.mode === "submit"
        ? '<div class="run-step" data-step="benchmark"><span class="step-dot"></span>Benchmark</div>'
        : "";
    return `
      <div class="running-top">
        <div class="running-spinner"></div>
        <div class="running-heading">
          <div class="eyebrow">${escapeHtml(job.mode === "submit" ? "Submit" : "Run")}</div>
          <h3>${job.mode === "submit" ? "Judging submission" : "Running correctness tests"}</h3>
          <p class="running-detail" id="running-detail"></p>
        </div>
        <div class="running-time">
          <span>Elapsed</span>
          <strong id="running-elapsed">0.0s</strong>
        </div>
      </div>
      <div class="running-progress-block">
        <div class="running-progress-meta">
          <span id="running-stage-label"></span>
          <span id="running-progress-label"></span>
        </div>
        <div class="progress-track" id="running-progress-track">
          <div class="progress-fill" id="running-progress-fill"></div>
        </div>
      </div>
      <div class="running-steps">
        <div class="run-step" data-step="compile"><span class="step-dot"></span>Compile</div>
        <div class="run-step" data-step="tests"><span class="step-dot"></span>Correctness</div>
        ${benchmarkStep}
      </div>
      <div class="running-note">Submissions are judged one at a time on the local GPU.</div>
    `;
  }

  function renderRunning(job) {
    const running = $("result-running");
    if (state.runningJobId !== job.id) {
      running.innerHTML = createRunningPanel(job);
      state.runningJobId = job.id;
    }
    $("result-empty").hidden = true;
    $("result-final").hidden = true;
    running.hidden = false;

    const stage = job.stage || "queued";
    const progress = job.progress || {};
    const benchmark = progress.benchmark;
    let stageLabel = "Queued";
    let progressLabel = "";
    let detail = "Waiting for the GPU.";
    let ratio = null;
    let indeterminate = true;

    if (stage === "compiling") {
      stageLabel = "Compiling";
      progressLabel = "Building solution";
      detail =
        job.language === "cuda"
          ? "Compiling the CUDA source with nvcc."
          : "Checking the solution for syntax errors.";
    } else if (stage === "preparing") {
      stageLabel = "Preparing";
      progressLabel = "Loading tests";
      detail = "Loading challenge tests and preparing the GPU runtime.";
    } else if (stage === "functional") {
      const total = Number(progress.total_tests) || 0;
      const completed = Number(progress.completed_tests) || 0;
      stageLabel = "Correctness tests";
      progressLabel = total ? `${completed} / ${total} complete` : "Running tests";
      detail = progress.current_test
        ? `Running ${progress.current_test} against the reference result.`
        : "Running the example and functional test cases against the reference.";
      if (total > 0) {
        ratio = Math.min(1, completed / total);
        indeterminate = false;
      }
    } else if (stage === "performance") {
      stageLabel = "Benchmarking";
      if (benchmark && benchmark.total) {
        const completed = Number(benchmark.completed) || 0;
        const total = Number(benchmark.total) || 0;
        if (benchmark.phase === "warmup") {
          progressLabel = "Warming up";
          ratio = 0;
          indeterminate = true;
        } else {
          progressLabel = `${completed} / ${total} timed runs`;
          ratio = Math.min(1, completed / total);
          indeterminate = false;
        }
        detail = "Warming up and timing the performance case. The median is the headline score.";
      } else {
        progressLabel = "Preparing";
        detail = "Preparing the performance case.";
      }
    } else if (stage === "done") {
      stageLabel = "Finishing";
      progressLabel = "Complete";
      detail = "Finalizing results.";
      ratio = 1;
      indeterminate = false;
    }

    $("running-stage-label").textContent = stageLabel;
    $("running-progress-label").textContent = progressLabel;
    $("running-detail").textContent = detail;
    const startedAt = Number(job.started_at) || Number(job.created_at) || Date.now() / 1000;
    $("running-elapsed").textContent = formatElapsed(Date.now() / 1000 - startedAt);
    const track = $("running-progress-track");
    const fill = $("running-progress-fill");
    track.classList.toggle("is-indeterminate", indeterminate);
    if (ratio === null) fill.style.width = "0%";
    else fill.style.width = `${Math.round(ratio * 100)}%`;

    const compileStep = running.querySelector('[data-step="compile"]');
    const testsStep = running.querySelector('[data-step="tests"]');
    const benchmarkStep = running.querySelector('[data-step="benchmark"]');
    const stageRank = {
      queued: 0,
      compiling: 1,
      preparing: 2,
      functional: 2,
      performance: 3,
      done: 4,
    }[stage];
    const rank = stageRank === undefined ? 0 : stageRank;
    if (compileStep) {
      compileStep.classList.toggle("is-active", stage === "compiling");
      compileStep.classList.toggle("is-done", rank > 1);
    }
    if (testsStep) {
      testsStep.classList.toggle(
        "is-active",
        stage === "preparing" || stage === "functional"
      );
      testsStep.classList.toggle("is-done", rank > 2);
    }
    if (benchmarkStep) {
      benchmarkStep.classList.toggle("is-active", stage === "performance");
      benchmarkStep.classList.toggle("is-done", stage === "done");
    }
  }

  async function pollJob(jobId) {
    let failures = 0;
    while (state.activeJob && state.activeJob.id === jobId) {
      await new Promise((resolve) => window.setTimeout(resolve, 450));
      let job;
      try {
        job = await api(`/api/submissions/${jobId}`);
        failures = 0;
      } catch (error) {
        failures += 1;
        if (failures >= 4) {
          state.activeJob = null;
          setSidebarLocked(false);
          refreshActionState();
          clearResult();
          showToast(`Lost connection to the judge: ${error.message}`, "error");
          return;
        }
        continue;
      }
      if (!state.activeJob || state.activeJob.id !== jobId) return;
      if (job.status === "completed") {
        finishJob(job);
        return;
      }
      renderRunning(job);
    }
  }

  function finishJob(job) {
    state.activeJob = null;
    setSidebarLocked(false);
    refreshActionState();
    renderFinal(job);
    if (job.verdict === "accepted") {
      if (job.mode === "submit") {
        markSolved(job.challenge_id);
        const timing = job.performance
          ? ` Median ${formatMs(job.performance.median_ms)}.`
          : "";
        showToast(`Accepted.${timing}`, "success");
      } else {
        showToast("All correctness tests passed.", "success");
      }
    }
  }

  async function runSubmission(mode) {
    if (state.activeJob) {
      showToast("A submission is already running.", "warn");
      return;
    }
    if (!state.detail || !state.language) {
      showToast("Select a challenge and a supported language first.", "warn");
      return;
    }
    const language = state.detail.languages.find((item) => item.id === state.language);
    if (!language || !language.available) {
      showToast(language?.reason || "This language is not available.", "warn");
      return;
    }
    if (!state.editor) return;
    const code = state.editor.getValue();
    if (!code.trim()) {
      showToast("Write some code before running the judge.", "warn");
      return;
    }
    saveDraftNow();

    state.activeJob = {
      id: null,
      challengeId: state.detail.id,
      language: state.language,
      mode,
    };
    state.result = null;
    state.resultTab = null;
    refreshActionState();
    setSidebarLocked(true);
    const pendingJob = {
      id: "pending",
      mode,
      language: state.language,
      status: "queued",
      stage: "queued",
      progress: {
        total_tests: null,
        completed_tests: 0,
        passed_tests: 0,
        current_test: null,
        current_index: null,
        benchmark: null,
      },
      created_at: Date.now() / 1000,
      started_at: null,
    };
    state.runningJobId = null;
    renderRunning(pendingJob);

    try {
      const job = await api("/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          challenge_id: state.detail.id,
          language: state.language,
          code,
          mode,
        }),
      });
      if (!state.activeJob) return;
      state.activeJob.id = job.id;
      state.runningJobId = null;
      renderRunning(job);
      pollJob(job.id);
    } catch (error) {
      state.activeJob = null;
      setSidebarLocked(false);
      refreshActionState();
      clearResult();
      showToast(`Could not start the submission: ${error.message}`, "error");
    }
  }

  // ---------------------------------------------------------------------------
  // Submission history
  // ---------------------------------------------------------------------------

  function languageLabel(languageId) {
    const id = String(languageId || "");
    const detailLanguage =
      state.detail && Array.isArray(state.detail.languages)
        ? state.detail.languages.find((language) => language.id === id)
        : null;
    if (detailLanguage) return detailLanguage.label;
    const metaLanguage =
      state.meta && Array.isArray(state.meta.languages)
        ? state.meta.languages.find((language) => language.id === id)
        : null;
    return metaLanguage ? metaLanguage.label : id.toUpperCase();
  }

  function formatHistoryTimestamp(value) {
    const timestamp = Number(value);
    if (!Number.isFinite(timestamp)) return "—";
    const date = new Date(timestamp * 1000);
    if (Number.isNaN(date.getTime())) return "—";
    return new Intl.DateTimeFormat(undefined, {
      year: "numeric",
      month: "short",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).format(date);
  }

  function historyTimestampTitle(value) {
    const timestamp = Number(value);
    if (!Number.isFinite(timestamp)) return "Unknown time";
    const date = new Date(timestamp * 1000);
    return Number.isNaN(date.getTime()) ? "Unknown time" : date.toLocaleString();
  }

  function historyEmptyMessage(mode) {
    if (mode === "submit") return "No saved submissions for this challenge yet.";
    if (mode === "run") return "No saved correctness runs for this challenge yet.";
    return "No saved runs for this challenge yet.";
  }

  function renderHistoryList() {
    const h = state.history;
    const list = $("history-list");
    const more = $("history-list-more");
    if (!list || !more) return;
    if (!h.entries.length) {
      list.innerHTML = `<div class="history-empty">${escapeHtml(
        h.loading ? "Loading history…" : historyEmptyMessage(h.mode)
      )}</div>`;
      more.hidden = true;
      return;
    }

    const scrollTop = list.scrollTop;
    list.innerHTML = h.entries
      .map((entry) => {
        const presentation = getPresentation(entry);
        const selected = entry.id === h.selectedId;
        const metaParts = [languageLabel(entry.language)];
        if (
          entry.tests_total !== null &&
          entry.tests_total !== undefined &&
          Number(entry.tests_total) > 0
        ) {
          metaParts.push(
            `${Number(entry.tests_passed) || 0}/${entry.tests_total} tests`
          );
        }
        if (
          entry.median_ms !== null &&
          entry.median_ms !== undefined &&
          Number.isFinite(Number(entry.median_ms))
        ) {
          metaParts.push(`Median ${formatMs(entry.median_ms)}`);
        }
        if (
          entry.elapsed_ms !== null &&
          entry.elapsed_ms !== undefined &&
          Number.isFinite(Number(entry.elapsed_ms))
        ) {
          metaParts.push(`${formatMs(entry.elapsed_ms)} total`);
        }
        return `<button
          type="button"
          class="history-item ${selected ? "is-selected" : ""}"
          data-history-id="${escapeHtml(entry.id)}"
          ${selected ? 'aria-current="true"' : ""}
        >
          <div class="history-item-top">
            <span class="history-verdict tone-${presentation.tone}">${escapeHtml(presentation.label)}</span>
            <span class="history-mode">${escapeHtml(entry.mode === "submit" ? "Submit" : "Run")}</span>
            <span class="history-time" title="${escapeHtml(historyTimestampTitle(entry.created_at))}">${escapeHtml(formatHistoryTimestamp(entry.created_at))}</span>
          </div>
          <div class="history-item-meta">${metaParts
            .map((part) => `<span>${escapeHtml(part)}</span>`)
            .join("")}</div>
        </button>`;
      })
      .join("");
    list.scrollTop = scrollTop;

    const hasMore = h.entries.length < h.total;
    more.hidden = !hasMore;
    const button = $("history-more-btn");
    if (button) {
      button.disabled = h.loading;
      const remaining = Math.max(0, h.total - h.entries.length);
      button.textContent = h.loading
        ? "Loading…"
        : remaining > 0
          ? `Load more (${remaining})`
          : "Load more";
    }
  }

  function updateHistoryFilters() {
    const filters = $("history-filters");
    if (!filters) return;
    filters.querySelectorAll(".history-filter").forEach((button) => {
      const active = button.dataset.historyMode === state.history.mode;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  function updateHistorySubtitle() {
    const h = state.history;
    const challengeName = state.detail ? state.detail.name : "";
    const subtitle = $("history-subtitle");
    if (!subtitle || !challengeName) return;
    if (h.loading) {
      subtitle.textContent = `${challengeName} · loading…`;
      return;
    }
    let label;
    if (h.mode === "submit") {
      label = h.total === 1 ? "saved submission" : "saved submissions";
    } else if (h.mode === "run") {
      label = h.total === 1 ? "saved correctness run" : "saved correctness runs";
    } else {
      label = h.total === 1 ? "saved entry" : "saved entries";
    }
    subtitle.textContent = `${challengeName} · ${h.total} ${label}`;
  }

  function markHistorySelection() {
    const list = $("history-list");
    if (!list) return;
    const selectedId = state.history.selectedId;
    list.querySelectorAll(".history-item").forEach((item) => {
      const selected = item.dataset.historyId === selectedId;
      item.classList.toggle("is-selected", selected);
      if (selected) item.setAttribute("aria-current", "true");
      else item.removeAttribute("aria-current");
    });
  }

  function renderHistoryDetailEmpty(message) {
    const detail = $("history-detail");
    if (!detail) return;
    detail.innerHTML = `<div class="history-detail-empty">${escapeHtml(message)}</div>`;
    detail.scrollTop = 0;
  }

  function renderHistoryDetail(job) {
    const detail = $("history-detail");
    if (!detail) return;
    if (!job) {
      renderHistoryDetailEmpty("Select a saved run to inspect its code and results.");
      return;
    }
    const presentation = getPresentation(job);
    const functional = job.functional || {};
    const testsValue =
      functional && functional.total
        ? `${functional.passed} / ${functional.total}`
        : "—";
    const medianValue = job.performance ? formatMs(job.performance.median_ms) : "—";
    const compileValue =
      job.compile &&
      job.compile.duration_ms !== null &&
      job.compile.duration_ms !== undefined
        ? formatMs(job.compile.duration_ms)
        : "—";
    const totalValue =
      job.elapsed_ms !== null && job.elapsed_ms !== undefined
        ? formatMs(job.elapsed_ms)
        : "—";
    const stats =
      summaryStat("Tests passed", testsValue) +
      summaryStat("Median", medianValue) +
      summaryStat("Compile", compileValue) +
      summaryStat("Total", totalValue);
    const languageInfo =
      state.detail && Array.isArray(state.detail.languages)
        ? state.detail.languages.find((language) => language.id === job.language)
        : null;
    const languageAvailable = Boolean(languageInfo && languageInfo.available);
    const canUseCode = languageAvailable && !state.activeJob;
    let useTitle = "Load this saved code into the editor";
    if (!languageInfo) useTitle = "Language is unavailable";
    else if (!languageInfo.available) {
      useTitle = languageInfo.reason || "Language is unavailable";
    } else if (state.activeJob) {
      useTitle = "Wait for the current run to finish";
    }
    const failureBanner =
      job.verdict !== "accepted" && job.error
        ? `<div class="failure-banner history-failure">${escapeHtml(job.error)}</div>`
        : "";
    const performanceSection = job.performance
      ? `<div class="history-section">
          <h4>Performance</h4>
          <div class="history-result-body">${renderPerformanceTab(job)}</div>
        </div>`
      : "";
    const outputOpen =
      job.verdict === "compile_error" || job.verdict === "internal_error"
        ? " open"
        : "";
    const modeLabel = job.mode === "submit" ? "Submit" : "Run";
    const titleLabel = job.mode === "submit" ? "Submission details" : "Run details";

    detail.innerHTML = `
      <div class="history-detail-head">
        <div class="history-detail-headline">
          <div class="history-item-top">
            <span class="history-verdict tone-${presentation.tone}">${escapeHtml(presentation.label)}</span>
            <span class="history-mode">${escapeHtml(modeLabel)}</span>
            <span class="history-language">${escapeHtml(languageLabel(job.language))}</span>
          </div>
          <h3>${escapeHtml(titleLabel)}</h3>
          <p class="history-detail-time" title="${escapeHtml(historyTimestampTitle(job.created_at))}">${escapeHtml(formatHistoryTimestamp(job.created_at))} · ${escapeHtml(totalValue)} total</p>
        </div>
        <div class="history-detail-actions">
          <button type="button" class="btn btn-secondary" data-history-use ${canUseCode ? "" : "disabled"} title="${escapeHtml(useTitle)}">Use this code</button>
        </div>
      </div>
      <p class="history-detail-subtitle">${escapeHtml(presentation.subtitle)}</p>
      ${failureBanner}
      <div class="summary-stats history-summary-stats">${stats}</div>
      <div class="history-section">
        <h4>Submitted code</h4>
        <pre class="history-code">${escapeHtml(job.code || "")}</pre>
      </div>
      <div class="history-section">
        <h4>Correctness tests</h4>
        <div class="history-result-body">${renderTestsTab(job)}</div>
      </div>
      ${performanceSection}
      <div class="history-section">
        <details class="history-output"${outputOpen}>
          <summary>Compiler and runtime output</summary>
          <div class="history-result-body">${renderOutputTab(job)}</div>
        </details>
      </div>
    `;
    detail.scrollTop = 0;
  }

  async function loadHistoryDetail(id) {
    const h = state.history;
    const token = ++h.detailToken;
    renderHistoryDetailEmpty("Loading saved results…");
    try {
      const detail = await api(`/api/history/${encodeURIComponent(id)}`);
      if (!h.open || token !== h.detailToken || h.selectedId !== id) return;
      h.detail = detail;
      renderHistoryDetail(detail);
    } catch (error) {
      if (!h.open || token !== h.detailToken || h.selectedId !== id) return;
      h.detail = null;
      renderHistoryDetailEmpty(`Could not load this entry: ${error.message}`);
      showToast(`Could not load history entry: ${error.message}`, "error");
    }
  }

  function selectHistoryEntry(id) {
    if (!id) return;
    const h = state.history;
    h.selectedId = id;
    markHistorySelection();
    if (h.detail && h.detail.id === id) {
      renderHistoryDetail(h.detail);
      return;
    }
    loadHistoryDetail(id);
  }

  async function loadHistoryPage(offset, append) {
    const h = state.history;
    if (!h.challengeId || !h.open) return;
    const token = ++h.requestToken;
    h.loading = true;
    if (!append) {
      h.entries = [];
      h.total = 0;
      h.selectedId = null;
      h.detail = null;
      h.detailToken += 1;
      renderHistoryDetailEmpty("Loading history…");
    }
    if (!append) updateHistorySubtitle();
    renderHistoryList();

    const params = new URLSearchParams();
    params.set("challenge_id", String(h.challengeId));
    params.set("limit", String(h.limit));
    params.set("offset", String(offset));
    if (h.mode !== "all") params.set("mode", h.mode);

    try {
      const data = await api(`/api/history?${params.toString()}`);
      if (!h.open || token !== h.requestToken) return;
      const items = data && Array.isArray(data.items) ? data.items : [];
      h.entries = append ? [...h.entries, ...items] : items;
      h.total =
        data && Number.isFinite(Number(data.total))
          ? Number(data.total)
          : h.entries.length;
      h.loading = false;
      if (!append) {
        h.selectedId = null;
        h.detail = null;
      } else if (
        h.selectedId &&
        !h.entries.some((entry) => entry.id === h.selectedId)
      ) {
        h.selectedId = null;
        h.detail = null;
      }
      renderHistoryList();
      updateHistorySubtitle();
      if (!h.selectedId) {
        if (h.entries.length) {
          selectHistoryEntry(h.entries[0].id);
        } else {
          renderHistoryDetailEmpty(historyEmptyMessage(h.mode));
        }
      }
    } catch (error) {
      if (!h.open || token !== h.requestToken) return;
      h.loading = false;
      if (!append) {
        h.entries = [];
        h.total = 0;
        h.selectedId = null;
        h.detail = null;
      }
      renderHistoryList();
      updateHistorySubtitle();
      if (!append) {
        $("history-list").innerHTML = `<div class="history-empty">Could not load history: ${escapeHtml(error.message)}</div>`;
        renderHistoryDetailEmpty("No history is available.");
      }
      showToast(`Could not load history: ${error.message}`, "error");
    }
  }

  function openHistory() {
    if (!state.detail) {
      showToast("Select a challenge first.", "warn");
      return;
    }
    if (state.activeJob) {
      showToast("Wait for the current run to finish before opening history.", "warn");
      return;
    }
    closeSidebar();
    clearAutoCompleteTimer();
    closeSignatureHelp();
    if (state.editor && typeof state.editor.closeHint === "function") {
      state.editor.closeHint();
    }

    const h = state.history;
    h.open = true;
    h.challengeId = state.detail.id;
    h.entries = [];
    h.total = 0;
    h.mode = "all";
    h.selectedId = null;
    h.detail = null;
    h.loading = true;
    h.requestToken += 1;
    h.detailToken += 1;

    $("history-modal").hidden = false;
    document.body.classList.add("history-open");
    updateHistoryFilters();
    updateHistorySubtitle();
    renderHistoryList();
    renderHistoryDetailEmpty("Loading history…");
    $("history-close").focus();
    loadHistoryPage(0, false);
  }

  function closeHistory() {
    if (!state.history.open) return;
    state.history.open = false;
    state.history.loading = false;
    state.history.requestToken += 1;
    state.history.detailToken += 1;
    $("history-modal").hidden = true;
    document.body.classList.remove("history-open");
    const button = $("history-btn");
    if (button && !button.disabled) button.focus();
  }

  function useHistoryCode(job) {
    if (!job || !state.detail || !state.editor) return;
    if (state.activeJob) {
      showToast("Wait for the current run to finish before loading code.", "warn");
      return;
    }
    if (Number(job.challenge_id) !== Number(state.detail.id)) {
      showToast("This entry belongs to another challenge.", "warn");
      return;
    }
    const language = state.detail.languages.find((item) => item.id === job.language);
    if (!language || !language.available) {
      showToast(language?.reason || "This language is not available.", "warn");
      return;
    }
    const code = typeof job.code === "string" ? job.code : "";
    if (job.language === state.language) {
      setEditorContent(code);
      updateEditorStatus();
      saveDraftNow();
    } else {
      selectLanguage(job.language, { code });
    }
    closeHistory();
    if (typeof state.editor.focus === "function") state.editor.focus();
    showToast("Loaded the saved code into the editor.", "info");
  }

  // ---------------------------------------------------------------------------
  // Events and boot
  // ---------------------------------------------------------------------------

  function bindEvents() {
    $("sidebar-toggle").addEventListener("click", () => {
      if ($("sidebar").classList.contains("is-open")) closeSidebar();
      else openSidebar();
    });
    $("sidebar-scrim").addEventListener("click", closeSidebar);
    $("challenge-search").addEventListener("input", renderSidebar);
    $("challenge-list").addEventListener("click", (event) => {
      const item = event.target.closest(".challenge-item");
      if (!item) return;
      if (state.activeJob) {
        showToast("Wait for the current run to finish before switching challenges.", "warn");
        return;
      }
      selectChallenge(Number(item.dataset.id));
    });
    $("language-tabs").addEventListener("click", (event) => {
      const button = event.target.closest(".lang-tab");
      if (!button || button.disabled) return;
      selectLanguage(button.dataset.language);
    });
    $("run-btn").addEventListener("click", () => runSubmission("run"));
    $("submit-btn").addEventListener("click", () => runSubmission("submit"));
    $("reset-btn").addEventListener("click", () => {
      if (state.activeJob || !state.detail || !state.language || !state.editor) return;
      const language = state.detail.languages.find((item) => item.id === state.language);
      if (!language) return;
      storageRemove(STORAGE.drafts(state.detail.id, state.language));
      if (state.draftTimer) {
        window.clearTimeout(state.draftTimer);
        state.draftTimer = null;
      }
      if (typeof state.editor.setOption === "function") {
        state.editor.setOption("mode", language.editor_mode || "text/plain");
      }
      setEditorContent(language.starter ?? "");
      updateEditorStatus();
      showToast("Restored the starter code.", "info");
    });
    $("result-final").addEventListener("click", (event) => {
      const tab = event.target.closest(".result-tab");
      if (!tab || !state.result) return;
      state.resultTab = tab.dataset.tab;
      renderResultTab();
    });
    $("history-btn").addEventListener("click", openHistory);
    $("history-close").addEventListener("click", closeHistory);
    $("history-backdrop").addEventListener("click", closeHistory);
    $("history-refresh").addEventListener("click", () => {
      if (!state.history.open) return;
      loadHistoryPage(0, false);
    });
    $("history-filters").addEventListener("click", (event) => {
      const button = event.target.closest(".history-filter");
      if (!button || !state.history.open) return;
      const mode = button.dataset.historyMode || "all";
      if (mode === state.history.mode) return;
      state.history.mode = mode;
      updateHistoryFilters();
      loadHistoryPage(0, false);
    });
    $("history-list").addEventListener("click", (event) => {
      const item = event.target.closest(".history-item");
      if (!item || !state.history.open) return;
      selectHistoryEntry(item.dataset.historyId);
    });
    $("history-more-btn").addEventListener("click", () => {
      if (!state.history.open || state.history.loading) return;
      loadHistoryPage(state.history.entries.length, true);
    });
    $("history-detail").addEventListener("click", (event) => {
      const button = event.target.closest("[data-history-use]");
      if (!button || button.disabled || !state.history.open) return;
      useHistoryCode(state.history.detail);
    });
    window.addEventListener("hashchange", () => {
      const id = parseHashChallenge();
      if (id && id !== Number(state.selectedId)) {
        selectChallenge(id, { force: true, updateHash: false });
      }
    });
    window.addEventListener("keydown", (event) => {
      if (state.history.open) {
        if (event.key === "Escape") {
          event.preventDefault();
          closeHistory();
        }
        return;
      }
      if (event.key === "Escape") {
        closeSidebar();
        return;
      }
      if (
        event.key === "/" &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.altKey
      ) {
        const target = event.target;
        const isTyping =
          target instanceof HTMLElement &&
          (["INPUT", "TEXTAREA"].includes(target.tagName) ||
            target.isContentEditable ||
            Boolean(target.closest(".CodeMirror")));
        if (!isTyping) {
          event.preventDefault();
          $("challenge-search").focus();
        }
      }
    });
    window.addEventListener("beforeunload", saveDraftNow);
    window.addEventListener("scroll", scheduleSignatureUpdate, true);
  }

  async function init() {
    loadSolved();
    state.preferredLanguage = storageGet(STORAGE.preferredLanguage);
    setupEditor();
    bindEvents();
    refreshActionState();

    try {
      const [meta, challengeData] = await Promise.all([
        api("/api/meta"),
        api("/api/challenges"),
      ]);
      state.meta = meta;
      state.challenges = Array.isArray(challengeData.challenges)
        ? challengeData.challenges
        : [];
      state.challengeById = new Map(
        state.challenges.map((challenge) => [Number(challenge.id), challenge])
      );
      renderEnvironment(meta);
      renderSidebar();

      const initialId =
        parseHashChallenge() || getLastChallenge() || (state.challenges[0] && state.challenges[0].id);
      if (initialId) {
        await selectChallenge(initialId, { force: true, updateHash: true });
      } else {
        showProblemMessage(
          "No challenges found",
          "The challenges directory does not contain any discoverable challenge folders.",
          ICONS.alert
        );
      }
    } catch (error) {
      $("judge-status").classList.add("is-limited");
      $("judge-status-text").textContent = "Judge offline";
      $("judge-status").title = error.message;
      $("challenge-list").innerHTML =
        '<div class="list-empty">Could not load challenges. Is the local judge server running?</div>';
      showProblemMessage(
        "Could not load the problem set",
        error.message || "The local judge API is not reachable.",
        ICONS.alert
      );
      showToast(`Could not load the problem set: ${error.message}`, "error");
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
