/* 文枢 LitVault — 前端单页应用（Vue 3，无需构建） */
(function () {
  "use strict";

  const { createApp, reactive, computed, watch, nextTick, onMounted } = Vue;

  /* ---------------- 基础工具 ---------------- */
  const STATUS = {
    queued: { label: "排队中", cls: "warn" },
    processing: { label: "解析中", cls: "warn" },
    ready: { label: "已入库", cls: "ok" },
    failed: { label: "失败", cls: "err" },
  };

  function fmtDate(s, short) {
    if (!s) return "";
    const d = new Date(s);
    if (isNaN(d)) return String(s).slice(0, 16);
    const p = (n) => String(n).padStart(2, "0");
    const y = d.getFullYear(), m = p(d.getMonth() + 1), day = p(d.getDate());
    if (short) return y + "-" + m + "-" + day;
    return y + "-" + m + "-" + day + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    if (n < 1024 * 1024 * 1024) return (n / 1048576).toFixed(1) + " MB";
    return (n / 1073741824).toFixed(2) + " GB";
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function renderMd(text) {
    let s = "";
    try {
      s = marked.parse(text || "", { breaks: true, gfm: true });
    } catch (e) {
      s = "<p>" + esc(text || "") + "</p>";
    }
    s = s.replace(/\[(\d{1,2})\]/g, '<a class="cite" data-i="$1">[$1]</a>');
    return DOMPurify.sanitize(s, { ADD_ATTR: ["data-i", "target", "rel"] });
  }
  function pct(v) { return Math.max(0, Math.min(100, Math.round((Number(v) || 0) * 100))); }
  function authorsText(a) {
    if (!a) return "";
    if (Array.isArray(a)) return a.join(", ");
    return String(a);
  }
  function arr(v) {
    if (Array.isArray(v)) return v;
    if (!v) return [];
    if (typeof v === "string") {
      try { const p = JSON.parse(v); return Array.isArray(p) ? p : [v]; } catch (e) { return v.split(/[,，;；]/).map((x) => x.trim()).filter(Boolean); }
    }
    return [];
  }

  /* ---------------- API ---------------- */
  function connectionError(path) {
    return new Error("无法连接文枢服务（" + path.split("?")[0] + "）。请双击 start.cmd 启动后重试。");
  }
  async function fetchApi(path, opts) {
    try {
      return await fetch(path, { credentials: "same-origin", ...opts });
    } catch (error) {
      if (error.name === "AbortError") throw error;
      throw connectionError(path);
    }
  }
  const api = {
    async request(path, opts) {
      opts = opts || {};
      const res = await fetchApi(path, opts);
      const ct = res.headers.get("content-type") || "";
      if (!res.ok) {
        let msg = res.status + " " + res.statusText;
        try {
          if (ct.includes("json")) { const j = await res.json(); msg = j.detail || j.message || msg; }
          else msg = (await res.text()).slice(0, 200) || msg;
        } catch (e) {}
        if (res.status === 401) { window.dispatchEvent(new CustomEvent("litvault:unauth")); }
        throw new Error(msg);
      }
      if (ct.includes("application/json")) return res.json();
      return res.text();
    },
    get(path, params) {
      let url = path;
      if (params) {
        const q = new URLSearchParams();
        Object.keys(params).forEach((k) => {
          const v = params[k];
          if (v === undefined || v === null || v === "") return;
          q.set(k, Array.isArray(v) ? v.join(",") : v);
        });
        const s = q.toString();
        if (s) url += (url.includes("?") ? "&" : "?") + s;
      }
      return this.request(url);
    },
    post(path, body) {
      return this.request(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    },
    put(path, body) {
      return this.request(path, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    },
    patch(path, body) {
      return this.request(path, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    },
    del(path) { return this.request(path, { method: "DELETE" }); },
    upload(path, formData, onProgress) {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", path);
        xhr.withCredentials = true;
        xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
        xhr.onload = () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            try { resolve(JSON.parse(xhr.responseText)); } catch (e) { resolve({}); }
          } else {
            let msg = "上传失败（" + xhr.status + "）";
            try { msg = JSON.parse(xhr.responseText).detail || msg; } catch (e) {}
            reject(new Error(msg));
          }
        };
        xhr.onerror = () => reject(connectionError(path));
        xhr.send(formData);
      });
    },
    /* 流式问答：逐事件回调 */
    async chat(payload, handlers, signal) {
      const res = await fetchApi("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal,
        credentials: "same-origin",
      });
      if (!res.ok) {
        let msg = res.status + " " + res.statusText;
        try { msg = (await res.json()).detail || msg; } catch (e) {}
        throw new Error(msg);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";
      let completed = false;
      while (true) {
        const { done, value } = await reader.read().catch((error) => {
          if (error.name === "AbortError") throw error;
          throw connectionError("/api/chat");
        });
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const block = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          let event = "message", data = "";
          block.split("\n").forEach((line) => {
            if (line.startsWith("event:")) event = line.slice(6).trim();
            else if (line.startsWith("data:")) data += line.slice(5).trim();
          });
          if (!data) continue;
          let obj = null;
          try { obj = JSON.parse(data); } catch (e) { continue; }
          if (event === "done") completed = true;
          if (handlers[event]) handlers[event](obj);
          else if (handlers.message) handlers.message(obj);
        }
      }
      if (!completed) throw new Error("问答连接提前结束。请检查服务窗口，再重试。");
    },
  };

  /* ---------------- 全局状态 ---------------- */
  const state = reactive({
    booted: false,
    bootError: "",
    meta: null,
    auth: { enabled: false, user: null, checking: true, username: "", password: "", error: "", busy: false },
    view: "dashboard",
    docId: "",
    toasts: [],
    stats: null,
    filters: { collections: [], tags: [], years: [], types: [], statuses: {} },
    docs: { category: "", items: [], total: 0, page: 1, pages: 1, pageSize: 12, q: "", status: "", collection: "", tag: "", year: "", docType: "", favorite: false, archived: false, sort: "created_desc", loading: false },
    uploads: [],
    uploading: false,
    libraryTotal: null,
    doc: null,
    docLoading: false,
    docTab: "summary",
    pageNo: 1,
    pageZoom: 100,
    figures: { docId: "", loading: false, items: [], error: "" },
    chunks: { items: [], total: 0, page: 1, pages: 1, loading: false },
    edit: { open: false },
    search: { category: "", q: "", mode: "hybrid", collection: "", tag: "", yearFrom: "", yearTo: "", topK: 8, result: null, loading: false, expand: null, expanding: false, elapsed: 0, done: false },
    chat: {
      conversations: [], conversationId: null, messages: [], question: "", streaming: false,
      category: "", focusChunk: "", docTitle: "", analysis: "synthesis", collection: "", mode: "answer", suggestions: [], evidence: [], meta: null, lastLatency: 0, docScope: null,
    },
    settings: { values: {}, meta: [], llm: null, embedding: null, loading: false, saving: false, testing: "", testResult: null, groups: [] },
    system: null,
    users: [], audit: { items: [], total: 0, actions: [], action: "", loading: false },
  });

  function toast(msg, kind) {
    const id = Math.random().toString(36).slice(2);
    state.toasts.push({ id, msg, kind: kind || "" });
    setTimeout(() => { const i = state.toasts.findIndex((t) => t.id === id); if (i >= 0) state.toasts.splice(i, 1); }, 4200);
  }
  window.addEventListener("unhandledrejection", (e) => {
    const m = (e.reason && e.reason.message) || "操作失败";
    toast(m, "err");
  });

  /* ---------------- 路由 ---------------- */
  function go(path) {
    const target = "#/" + String(path || "dashboard").replace(/^#?\/?/, "");
    if (location.hash === target) applyRoute();
    else location.hash = target;
  }
  function currentRoute() {
    const raw = location.hash.replace(/^#\/?/, "");
    const parts = raw.split("?")[0].split("/").filter(Boolean);
    return parts.length ? parts : ["dashboard"];
  }

  async function applyRoute() {
    const parts = currentRoute();
    const root = parts[0] || "dashboard";
    if (root === "doc" && parts[1]) {
      const params = new URLSearchParams(location.hash.split("?")[1] || "");
      const page = Number(params.get("page"));
      state.view = "doc";
      state.docId = parts[1];
      state.pageNo = Number.isInteger(page) && page > 0 ? page : 1;
      state.pageZoom = 100;
      state.docTab = page > 0 ? "viewer" : "summary";
      state.edit.open = false;
      await loadDoc(parts[1]);
    } else if (root === "library") {
      state.view = "library";
      loadFilters();
      await loadDocs();
    } else if (root === "search") {
      state.view = "search";
      loadFilters();
    } else if (root === "chat") {
      state.view = "chat";
      loadFilters();
      if (parts[1]) {
        state.chat.docScope = null;
        state.chat.focusChunk = "";
        await openConversation(parts[1]);
      } else if (!state.chat.messages.length) startNewChat(false);
      loadConversations();
    } else if (root === "settings") {
      state.view = "settings";
      loadSettings();
    } else if (root === "reports" && canManageLibrary()) {
      state.view = "reports";
      await loadReports(parts[1]);
    } else {
      state.view = "dashboard";
      await loadDashboard();
    }
    if (state.view !== "doc") window.scrollTo({ top: 0 });
  }

  /* ---------------- 数据加载 ---------------- */
  async function boot() {
    state.bootError = "";
    state.booted = false;
    try {
      const meta = await api.get("/api/meta");
      if (!meta || typeof meta.auth_enabled !== "boolean") {
        throw new Error("当前地址没有返回文枢应用信息。请从 start.cmd 打开的地址访问。");
      }
      state.meta = meta;
      state.auth.user = null;
      if (state.meta.auth_enabled) {
        try {
          const st = await api.get("/api/auth/status");
          state.auth.user = st.user || null;
        } catch (e) {}
      }
    } catch (e) {
      state.bootError = e.message;
      return;
    } finally {
      state.auth.checking = false;
      state.booted = !state.bootError;
    }
    if (!state.meta.auth_enabled || state.auth.user) {
      loadLibraryTotal();
      applyRoute();
    }
  }

  async function loadDashboard() {
    try {
      const [stats, filters] = await Promise.all([
        api.get("/api/stats").catch(() => null),
        api.get("/api/filters").catch(() => null),
      ]);
      if (stats) state.stats = stats;
      if (filters) state.filters = filters;

    } catch (e) { toast(e.message, "err"); }
  }
  async function loadLibraryTotal() {
    try {
      const r = await api.get("/api/documents", { page_size: 1 });
      state.libraryTotal = r.library_total;
    } catch {}
  }
  async function loadStats() {
    try { state.stats = await api.get("/api/stats"); } catch (e) {}
  }
  async function loadFilters() {
    try { state.filters = await api.get("/api/filters"); } catch (e) {}
  }

  function docParams() {
    const d = state.docs;
    return {
      q: d.q, category: d.category, status: d.status, collection: d.collection, tag: d.tag, year: d.year,
      doc_type: d.docType, favorite: d.favorite, archived: d.archived, sort: d.sort, page: d.page, page_size: d.pageSize,
    };
  }
  async function loadDocs() {
    state.docs.loading = true;
    try {
      const r = await api.get("/api/documents", docParams());
      state.docs.items = r.items || [];
      state.docs.storage = r.storage || null;
      state.docs.total = r.total || 0;
      if (r.library_total != null) state.libraryTotal = r.library_total;
      state.docs.pages = r.pages || 1;
      if (state.docs.items.some((x) => x.status === "queued" || x.status === "processing")) {
        setTimeout(() => { if (state.view === "library") loadDocs(); }, 2600);
      }
    } catch (e) { toast(e.message, "err"); } finally { state.docs.loading = false; }
  }
  function setDocFilter(key, value) {
    state.docs[key] = value;
    if (key !== "page") state.docs.page = 1;
    loadDocs();
  }
  function resetDocFilters() {
    Object.assign(state.docs, { category: "", q: "", status: "", collection: "", tag: "", year: "", docType: "", favorite: false, archived: false, sort: "created_desc", page: 1 });
    loadDocs();
  }

  async function loadDoc(id) {
    state.docLoading = true;
    state.chunks.items = [];
    try {
      state.doc = await api.get("/api/documents/" + id);
      if (state.docTab === "chunks") loadChunks(1);
      if (state.docTab === "summary") loadFigures();
    } catch (e) {
      toast(e.message, "err");
      state.doc = null;
    } finally { state.docLoading = false; }
  }
  async function loadChunks(page) {
    if (!state.doc) return;
    state.chunks.loading = true;
    try {
      const r = await api.get("/api/documents/" + state.doc.id + "/chunks", { page: page || 1, page_size: 8 });
      state.chunks.items = r.items || [];
      state.chunks.total = r.total || 0;
      state.chunks.pages = r.pages || 1;
      state.chunks.page = page || 1;
    } catch (e) { toast(e.message, "err"); } finally { state.chunks.loading = false; }
  }
  function switchDocTab(tab) {
    state.docTab = tab;
    if (tab === "chunks" && !state.chunks.items.length) loadChunks(1);
    if (tab === "summary") loadFigures();
  }
  async function loadFigures(force = false) {
    const doc = state.doc;
    if (!doc || !/\.pdf$/i.test(doc.filename || "")) return;
    if (!force && state.figures.docId === doc.id) return;
    state.figures = { docId: doc.id, loading: true, items: [], error: "" };
    const current = state.figures;
    try {
      current.items = (await api.get("/api/documents/" + doc.id + "/figures")).items || [];
    } catch (e) {
      current.error = e.message;
    } finally {
      current.loading = false;
    }
  }
  function canManageLibrary() {
    return !state.meta?.auth_enabled || state.auth.user?.role === "admin";
  }
  async function saveDocMeta() {
    if (!state.doc) return;
    try {
      await api.patch("/api/documents/" + state.doc.id, {
        title: state.edit.title,
        authors: state.edit.authors.split(/、/).map((s) => s.trim()).filter(Boolean),
        year: state.edit.year === "" ? null : Number(state.edit.year),
        venue: state.edit.venue,
        doi: state.edit.doi,
        archived: state.edit.archived,
        allow_retrieval: state.edit.allow_retrieval,
        categories: state.edit.autoCategories ? null : state.edit.categories.split(/[,，、]/).map(s => s.trim()).filter(Boolean),
        collection: state.edit.collection,
        tags: state.edit.tags.split(/[,，;；]/).map((s) => s.trim()).filter(Boolean),
        confidentiality: state.edit.confidentiality,
      });
      state.edit.open = false;
      toast("文献信息已更新", "ok");
      loadDoc(state.doc.id);
    } catch (e) { toast(e.message, "err"); }
  }
  async function toggleFavorite(doc) {
    try {
      const favorite = !doc.favorite;
      await api.patch("/api/documents/" + doc.id, { favorite });
      if (state.doc && state.doc.id === doc.id) state.doc.favorite = favorite;
      doc.favorite = favorite;
      if (state.view === "library" && state.docs.favorite) loadDocs();
      toast(doc.favorite ? "已加入收藏" : "已取消收藏", "ok");
    } catch (e) { toast(e.message, "err"); }
  }
  async function docAction(doc, action) {
    try {
      if (action === "delete") {
        if (!confirm("确定删除《" + doc.title + "》？原始文件与索引都会移除。")) return;
        await api.del("/api/documents/" + doc.id);
        toast("已删除", "ok");
        loadLibraryTotal();
        if (state.view === "doc") go("library"); else loadDocs();
        return;
      }
      const task = await api.post("/api/documents/" + doc.id + "/" + action);
      const label = { retry: "重新解析", reindex: "重建向量", "refresh-summary": "重新生成摘要" }[action];
      toast("已提交" + label, "ok");
      pollUpload(task.job_id, doc.id, label);
      loadDoc(doc.id);
    } catch (e) { toast(e.message, "err"); }
  }

  /* 上传 */
  function pickFiles() { document.getElementById("file-input").click(); }
  async function handleFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    state.uploading = true;
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    fd.append("collection", state.docs.collection || "默认文库");
    fd.append("tags", "");
    fd.append("confidentiality", "internal");
    try {
      const r = await api.upload("/api/documents/upload", fd);
      (r.items || []).forEach((it) => {
        if (it.error) { toast(it.filename + "：" + it.error, "err"); return; }
        if (it.duplicate) { toast("已存在相同原件：" + (it.title || it.filename), ""); return; }
        state.uploads.push({ filename: it.filename || it.title, title: it.title || it.filename, docId: it.id, jobId: it.job_id, progress: 2, status: "queued", error: "" });
        toast("已提交解析：" + (it.title || it.filename), "ok");
        pollUpload(it.job_id, it.id);
      });
      loadDocs();
    } catch (e) { toast(e.message, "err"); } finally { state.uploading = false; }
  }
  async function pollUpload(jobId, docId, label = "入库") {
    if (!jobId) return;
    const item = state.uploads.find((u) => u.jobId === jobId);
    const timer = setInterval(async () => {
      try {
        const job = await api.get("/api/jobs/" + jobId);
        if (item) {
          item.progress = job.progress || 0;
          item.status = job.status;
          item.stage = job.stage || "";
          item.error = job.error || "";
        }
        if (job.status === "done" || job.status === "failed" || job.status === "error") {
          clearInterval(timer);
          if (job.status === "failed") toast((item ? item.title : "文献") + " " + label + "失败：" + (job.error || "未知错误"), "err");
          else toast((item ? item.title : "文献") + " " + label + "完成", "ok");
          if (state.view === "library") loadDocs();
          if (state.view === "doc" && state.docId === docId) loadDoc(docId);
          loadStats();
        }
      } catch (e) { clearInterval(timer); }
    }, 1300);
  }
  function dropOver(e) { e.currentTarget.classList.add("over"); }
  function dropLeave(e) { e.currentTarget.classList.remove("over"); }
  function dropFiles(e) {
    e.currentTarget.classList.remove("over");
    handleFiles(e.dataTransfer.files);
  }

  /* 检索 */
  let searchVersion = 0;
  async function runSearch(q) {
    if (q !== undefined) state.search.q = q;
    const s = state.search;
    if (!s.q.trim()) return;
    const version = ++searchVersion;
    s.expand = null;
    s.loading = true;
    const t0 = performance.now();
    try {
      const r = await api.get("/api/search", {
        q: s.q.trim(), category: s.category || undefined, mode: s.mode, collection: s.collection || undefined, tags: s.tag || undefined,
        year_from: s.yearFrom || undefined, year_to: s.yearTo || undefined, top_k: s.topK || 8,
      });
      if (version !== searchVersion) return;
      s.result = r;
      s.elapsed = Math.round(performance.now() - t0);
    } catch (e) {
      if (version !== searchVersion) return;
      s.result = null;
      toast("检索失败：" + e.message, "err");
    } finally { if (version === searchVersion) s.loading = false; }
  }
  async function expandQuery() {
    const s = state.search;
    if (!s.q.trim()) { toast("先输入关键词，再让 AI 联想", ""); return; }
    s.expanding = true;
    try {
      s.expand = await api.post("/api/search/expand", { q: s.q.trim(), related: true, category: s.category, collection: s.collection, tags: s.tag, year_from: s.yearFrom || null, year_to: s.yearTo || null });
    } catch (e) { toast(e.message, "err"); } finally { s.expanding = false; }
  }
  function openDoc(docOrId, page) {
    const id = typeof docOrId === "string" ? docOrId : (docOrId.doc_id || docOrId.id);
    go("doc/" + id + (page ? "?page=" + encodeURIComponent(page) : ""));
  }
  function handleCiteClick(e) {
    const a = e.target.closest && e.target.closest("a.cite");
    if (!a) return;
    e.preventDefault();
    const idx = a.getAttribute("data-i");
    const el = e.currentTarget.querySelector('.ev[data-idx="' + idx + '"]');
    if (el) { el.scrollIntoView({ behavior: "smooth", block: "center" }); el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 1200); return; }
    if (window.__lastEvidence && window.__lastEvidence[idx - 1]) {
      const ev = window.__lastEvidence[idx - 1];
      openDoc(ev.doc_id, ev.page);
    }
  }

  /* 问答 */
  async function loadConversations() {
    try {
      const r = await api.get("/api/conversations", { limit: 60 });
      state.chat.conversations = r.items || [];
    } catch (e) {}
  }
  async function loadSuggestions() {
    try {
      const r = await api.get("/api/chat/suggestions");
      state.chat.suggestions = r.items || r || [];
    } catch (e) {}
  }
  function startNewChat(navigate) {
    state.chat.conversationId = null;
    state.chat.focusChunk = "";
    state.chat.docTitle = "";
    state.chat.docScope = null;
    state.chat.messages = [];
    state.chat.evidence = [];
    state.chat.meta = null;
    state.chat.question = "";
    loadSuggestions();
    if (navigate !== false) go("chat");
  }
  async function openConversation(id) {
    try {
      const r = await api.get("/api/conversations/" + id);
      const conv = r.conversation || r.conv || r;
      state.chat.conversationId = conv.id || id;
      const scope = typeof conv.scope === "string" ? safeParse(conv.scope) : conv.scope || {};
      state.chat.category = scope.category || "";
      state.chat.collection = scope.collection || "";
      state.chat.docScope = scope.doc_ids?.length === 1 ? scope.doc_ids[0] : null;
      state.chat.focusChunk = scope.focus_chunk || "";
      state.chat.docTitle = "";
      state.chat.messages = (r.messages || []).map((m) => ({
        role: m.role, content: m.content,
        citations: typeof m.citations === "string" ? safeParse(m.citations) : (m.citations || []),
        evidence: m.evidence || [], model: m.model, latency_ms: m.latency_ms,
        created_at: m.created_at,
      }));
      loadSuggestions();
    } catch (e) { toast(e.message, "err"); }
  }
  function safeParse(s) { try { return JSON.parse(s); } catch (e) { return []; } }

  let abortCtrl = null;
  async function sendChat() {
    const c = state.chat;
    const q = (c.question || "").trim();
    if (!q || c.streaming) return;
    c.question = "";
    c.messages.push({ role: "user", content: q, created_at: new Date().toISOString() });
    const idx = c.messages.length;
    c.messages.push({ role: "assistant", content: "", streaming: true, evidence: [], citations: [], confidence: 0, refused: false });
    c.streaming = true;
    const scroll = () => {
      const el = document.getElementById("chat-scroll");
      if (el) nextTick(() => { el.scrollTop = el.scrollHeight; });
    };
    scroll();
    abortCtrl = new AbortController();
    const payload = {
      question: q, conversation_id: c.conversationId || undefined, mode: c.mode,
      focus_chunk: c.focusChunk || undefined, analysis: c.analysis, category: c.category || undefined, collection: c.collection || undefined, top_k: 8, doc_ids: c.docScope ? [c.docScope] : undefined,
    };
    try {
      await api.chat(payload, {
        meta(m) {
          c.conversationId = m.conversation_id || c.conversationId;
          c.meta = m;
          const msg = c.messages[idx];
          msg.evidence = m.evidence || [];
          msg.confidence = m.confidence || 0;
          msg.demo = !!m.demo;
          msg.model = m.model;
          msg.refused = !!m.refused;
          msg.scope = m.scope;
          window.__lastEvidence = msg.evidence;
          scroll();
        },
        delta(d) {
          const msg = c.messages[idx];
          msg.content = (msg.content || "") + (d.text || "");
          scroll();
        },
        done(d) {
          const msg = c.messages[idx];
          msg.content = d.answer || msg.content;
          msg.citations = d.citations || [];
          msg.refused = !!d.refused;
          msg.latency_ms = d.latency_ms;
          msg.streaming = false;
          c.lastLatency = d.latency_ms || 0;
          if (d.error) msg.error = d.error;
          scroll();
          loadConversations();
          if (c.conversationId && location.hash.indexOf("#/chat") === 0) {
            history.replaceState(null, "", "#/chat/" + c.conversationId);
          }
        },
        error(e) { toast("生成失败：" + ((e && e.detail) || ""), "err"); },
      }, abortCtrl.signal);
    } catch (e) {
      if (e.name === "AbortError") {
        const msg = c.messages[idx]; if (msg) msg.streaming = false;
      } else {
        toast(e.message, "err");
        const msg = c.messages[idx]; if (msg) { msg.streaming = false; msg.error = e.message; }
      }
    } finally {
      c.streaming = false;
      abortCtrl = null;
      const msg = c.messages[idx];
      if (msg && msg.streaming) msg.streaming = false;
      if (msg && !msg.content) msg.content = "（没有生成内容，请重试或检查模型配置）";
    }
  }
  function stopChat() { if (abortCtrl) abortCtrl.abort(); }
  function askQuestion(text) {
    state.chat.question = text;
    if (state.view !== "chat") go("chat");
    sendChat();
  }
  function askSearchHit(hit) {
    if (state.chat.streaming) { toast("请先完成当前回答"); return; }
    startNewChat(false);
    Object.assign(state.chat, { docScope: hit.doc_id, docTitle: hit.doc_title, focusChunk: hit.chunk_id,
      mode: "answer", category: "", collection: "", question: state.search.q });
    go("chat");
    sendChat();
  }
  function askFromDoc(text) {
    state.chat.focusChunk = "";
    state.chat.category = "";
    state.chat.docTitle = state.doc?.title || "";
    state.chat.docScope = state.doc ? state.doc.id : null;
    state.chat.collection = "";
    state.chat.question = text;
    go("chat");
    sendChat();
  }
  function useEvidence(ev) { openDoc(ev.doc_id, ev.page); }
  function docFile(d, dl) {
    if (d && d.id) window.open("/api/documents/" + d.id + (dl ? "/download" : "/file"), "_blank");
  }
  function exportDoc(fmt) {
    if (state.doc && state.doc.id) window.open("/api/documents/" + state.doc.id + "/export?fmt=" + fmt, "_blank");
  }
  function goPage(p) { state.pageNo = Math.max(1, p); }
  function docTab(t) { switchDocTab(t); }
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); toast("已复制", "ok"); } catch (e) { toast("复制失败", "err"); }
  }
  async function deleteConversation(id, ev) {
    if (ev) ev.stopPropagation();
    if (!confirm("删除这条对话？")) return;
    try {
      await api.del("/api/conversations/" + id);
      if (state.chat.conversationId === id) startNewChat(false);
      loadConversations();
      toast("已删除", "ok");
    } catch (e) { toast(e.message, "err"); }
  }

  /* 设置 */
  const SETTING_GROUPS = { llm: "大模型", embedding: "向量模型", retrieval: "检索", chat: "问答", security: "安全与审计", ui: "界面", app: "应用" };
  async function loadSettings() {
    state.settings.loading = true;
    try {
      const r = await api.get("/api/settings");
      state.settings.values = Object.assign({}, r.values || {});
      state.settings.storage = r.storage;
      state.settings.dataDir = r.storage?.saved || "";
      state.settings.meta = Array.isArray(r.meta) ? r.meta :
        Object.entries(r.meta || {}).map(([key, item]) => ({ ...item, key, set: Boolean(r.values?.[key + ".set"]) }));
      state.settings.llm = r.llm || {};
      state.settings.embedding = r.embedding || {};
      state.settings.groups = buildSettingsGroups(state.settings.meta);
      if (canManageLibrary()) loadSystem();
    } catch (e) { toast(e.message, "err"); } finally { state.settings.loading = false; }
  }
  async function inspectStorageDirectory() {
    const s = state.settings;
    const value = s.dataDir;
    s.inspectingStorage = true;
    s.storagePreview = null;
    s.storageError = "";
    try {
      const preview = await api.post("/api/settings/storage/inspect", { data_dir: value });
      if (s.dataDir === value) s.storagePreview = preview;
    } catch (e) {
      if (s.dataDir === value) s.storageError = e.message;
    } finally {
      s.inspectingStorage = false;
    }
  }
  function resetStoragePreview() {
    state.settings.storagePreview = null;
    state.settings.storageError = "";
  }
  async function saveStorageDirectory(createEmpty = false) {
    state.settings.savingStorage = true;
    try {
      const saved = await api.put("/api/settings/storage", { data_dir: state.settings.dataDir, create_empty: createEmpty });
      Object.assign(state.settings.storage, saved);
      state.settings.dataDir = state.settings.storage.saved;
      resetStoragePreview();
      toast("目录已保存，下次启动时生效", "ok");
    } catch (e) {
      state.settings.storageError = e.message;
    } finally {
      state.settings.savingStorage = false;
    }
  }
  async function browseStorageDirectory() {
    state.settings.browsingStorage = true;
    try {
      const result = await api.post("/api/settings/storage/browse");
      if (result.directory) {
        state.settings.dataDir = result.directory;
        await inspectStorageDirectory();
      }
    } catch (e) {
      toast(e.message, "err");
    } finally {
      state.settings.browsingStorage = false;
    }
  }
  async function stopDesktop() {
    if (!confirm("停止文枢服务？正在执行的入库任务会在下次启动时重新排队。")) return;
    try {
      await api.post("/api/desktop/stop");
      state.booted = false;
      state.bootError = "文枢服务正在停止。请稍候，再双击 start.cmd 启动。";
    } catch (e) {
      toast(e.message, "err");
    }
  }
  async function restartDesktop() {
    const s = state.settings;
    s.restartingStorage = true;
    s.storageError = "";
    try {
      const { instance } = await api.request("/api/health", { cache: "no-store" });
      await api.post("/api/desktop/stop?restart=true");
      for (let attempt = 0; attempt < 30; attempt++) {
        await new Promise((resolve) => setTimeout(resolve, 500));
        try {
          const health = await api.request("/api/health", { cache: "no-store" });
          if (health.instance && health.instance !== instance) {
            location.reload();
            return;
          }
        } catch {}
      }
      s.storageError = "服务仍在重启。稍后刷新页面，或双击 start.cmd 重新打开。";
    } catch (e) {
      s.storageError = e.message;
    } finally {
      s.restartingStorage = false;
    }
  }
  function buildSettingsGroups(meta) {
    const groups = {};
    meta.forEach((m) => {
      const g = m.group || "app";
      (groups[g] = groups[g] || []).push(m);
    });
    return Object.keys(groups).map((g) => ({ key: g, label: SETTING_GROUPS[g] || g, items: groups[g] }));
  }
  function metaFor(key) { return state.settings.meta.find((m) => m.key === key) || {}; }
  function settingType(key) {
    const m = metaFor(key);
    return m.type || (typeof state.settings.values[key] === "boolean" ? "bool" : typeof state.settings.values[key] === "number" ? "number" : "string");
  }
  async function saveSettings() {
    state.settings.saving = true;
    try {
      const payload = {};
      Object.keys(state.settings.values).forEach((k) => {
        const v = state.settings.values[k];
        if (v === "" && (k.endsWith("api_key"))) return; /* 留空表示不修改 */
        payload[k] = v;
      });
      await api.put("/api/settings", payload);
      toast("设置已保存", "ok");
      await loadSettings();
      state.meta = await api.get("/api/meta").catch(() => state.meta);
    } catch (e) { toast(e.message, "err"); } finally { state.settings.saving = false; }
  }
  async function testLLM() {
    state.settings.testing = "llm";
    try { state.settings.testResult = Object.assign({ kind: "llm" }, await api.post("/api/settings/test-llm")); }
    catch (e) { state.settings.testResult = { kind: "llm", ok: false, message: e.message }; }
    finally { state.settings.testing = ""; }
  }
  async function testEmbedding() {
    state.settings.testing = "embedding";
    try { state.settings.testResult = Object.assign({ kind: "embedding" }, await api.post("/api/settings/test-embedding")); }
    catch (e) { state.settings.testResult = { kind: "embedding", ok: false, message: e.message }; }
    finally { state.settings.testing = ""; }
  }
  async function reindexAll() {
    if (!confirm("将对全部已入库文献重新计算向量（演示模式为哈希向量，配置远程模型后会调用接口）。继续？")) return;
    try {
      const task = await api.post("/api/settings/reindex", { all_docs: true });
      if (task.job_id) {
        toast("已提交全库向量重建", "ok");
        pollUpload(task.job_id, null, "全库向量重建");
      }
    }
    catch (e) { toast(e.message, "err"); }
  }
  async function loadSystem() {
    try {
      const [sys, users] = await Promise.all([api.get("/api/admin/system"), api.get("/api/admin/users").catch(() => null)]);
      state.system = sys;
      if (users) state.users = users.items || [];
    } catch (e) {}
  }
  async function loadAudit() {
    state.audit.loading = true;
    try {
      const r = await api.get("/api/admin/audit", { limit: 60, action: state.audit.action });
      state.audit.items = r.items || [];
      state.audit.total = r.total || 0;
      state.audit.actions = r.actions || [];
    } catch (e) { toast(e.message, "err"); } finally { state.audit.loading = false; }
  }

  /* 登录 */
  async function doLogin() {
    state.auth.busy = true;
    state.auth.error = "";
    try {
      const r = await api.post("/api/auth/login", { username: state.auth.username, password: state.auth.password });
      state.auth.user = r.user || { username: state.auth.username, role: "admin" };
      state.auth.password = "";
      toast("登录成功", "ok");
      loadLibraryTotal();
      applyRoute();
    } catch (e) {
      state.auth.error = e.message;
    } finally { state.auth.busy = false; }
  }
  async function doLogout() {
    try { await api.post("/api/auth/logout"); } catch (e) {}
    state.auth.user = null;
    location.reload();
  }
  window.addEventListener("litvault:unauth", () => {
    if (state.meta && state.meta.auth_enabled) state.auth.user = null;
  });
  window.addEventListener("hashchange", () => applyRoute());

  /* 初始化 */
  watch(() => state.view, (v) => {
    if (v === "chat" && !state.chat.messages.length) loadSuggestions();
  });

  /* ---------------- 组件 ---------------- */
  const EMPTY = { template: '<div class="empty"><div class="big">◌</div><div>{{ text }}</div></div>', props: { text: { type: String, default: "暂无数据" } } };

  const StatusTag = {
    template: '<span class="tag" :class="cls">{{ item.label }}</span>',
    props: { doc: { type: Object, required: true } },
    computed: {
      st() { return STATUS[this.doc.status] || { label: this.doc.status || "未知", cls: "" }; },
      cls() { return this.st.cls; },
      item() { return this.st; },
    },
  };

  const DocCard = {
    setup() { return { canManageLibrary }; },
    components: { StatusTag },
    props: { doc: { type: Object, required: true } },
    methods: { open() { openDoc(this.doc); }, fav(e) { e.stopPropagation(); toggleFavorite(this.doc); } },
    template: `
    <div class="card doc-card" @click="open">
      <div class="row" style="justify-content:space-between;align-items:flex-start">
        <div class="t grow">{{ doc.title || doc.filename }}</div>
        <StatusTag :doc="doc" />
      </div>
      <div class="meta">
        <span v-if="doc.year">{{ doc.year }}</span>
        <span v-if="doc.venue" style="max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ doc.venue }}</span>
        <span v-if="doc.page_count">{{ doc.page_count }} 页</span>
        <span v-for="name in doc.categories" :key="name" class="tag brand">{{ name }}</span>
        <span v-if="doc.collection" class="tag">{{ doc.collection }}</span>
      </div>
      <div class="meta" v-if="doc.authors && doc.authors.length">
        <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ doc.authors.join('、') }}</span>
      </div>
      <div class="abs" v-if="doc.abstract">{{ doc.abstract }}</div>
      <div class="row" v-if="doc.status === 'processing' || doc.status === 'queued'" style="gap:10px">
        <div class="progress grow"><i :style="{width: (doc.progress||0) + '%'}"></i></div>
        <span class="tiny muted">{{ doc.stage || '处理中' }}</span>
      </div>
      <div class="row" v-if="doc.status === 'failed'" style="justify-content:space-between">
        <span class="tag err" style="max-width:70%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ doc.error || '解析失败' }}</span>
        <button class="btn sm" @click.stop="open">查看</button>
      </div>
      <div class="row wrap" v-if="doc.tags && doc.tags.length">
        <span class="tag" v-for="t in doc.tags.slice(0,3)" :key="t">{{ t }}</span>
      </div>
      <div class="row" style="justify-content:space-between;margin-top:auto">
        <span class="tiny muted">{{ doc.status === 'ready' ? 'AI 摘要已生成' : '' }}</span>
        <button class="icon-btn" title="收藏" v-if="canManageLibrary()" @click="fav">{{ doc.favorite ? '★' : '☆' }}</button>
      </div>
    </div>`,
  };

  const DashboardView = {
    components: { StatusTag },
    setup() { return { state, canManageLibrary, fmtDate, askQuestion, openDoc, go }; },
    computed: {
      counts() { return state.stats?.counts || {}; },
      metrics() {
        return [
          { label: "文献总数", value: this.counts.documents, unit: "篇" },
          { label: "已入库", value: this.counts.ready, unit: "篇" },
          { label: "可检索片段", value: this.counts.chunks, unit: "段" },
          { label: "问答会话", value: this.counts.conversations, unit: "个" },
        ];
      },
      breakdown() {
        return ["ready", "processing", "failed"].map(key => ({
          key, label: key === "processing" ? "待处理" : STATUS[key].label,
          count: this.counts[key] || 0,
          percent: Math.round((this.counts[key] || 0) / (this.counts.documents || 1) * 100),
        }));
      },
      recent() { return state.stats?.recent_documents || []; },
      questions() { return (state.stats?.suggested_questions || []).slice(0, 4); },
    },
    methods: {
      openStatus(status) {
        Object.assign(state.docs, { category: "", q: "", status, collection: "", tag: "", year: "", docType: "", favorite: false, archived: false, page: 1 });
        go("library");
      },
    },
    template: `
    <div class="stack overview">
      <section class="hero overview-hero" aria-labelledby="overview-title">
        <div class="overview-hero-body">
          <div>
            <h2 id="overview-title">文献工作台</h2>
            <p>整理研究文献，快速找到关键段落，沿着引用回到原文。</p>
          </div>
          <div class="actions">
            <button class="btn primary" @click="go('library')">{{ canManageLibrary() ? '上传与管理文献' : '浏览文献' }}</button>
            <button class="btn" @click="go('chat')">文献问答</button>
          </div>
        </div>
        <div class="stat-row" v-if="state.stats">
          <div class="stat" v-for="metric in metrics" :key="metric.label">
            <b>{{ (metric.value || 0).toLocaleString() }} <small>{{ metric.unit }}</small></b>
            <span>{{ metric.label }}</span>
          </div>
        </div>
      </section>
      <div class="overview-grid">
        <section class="card card-pad" v-if="state.stats">
          <h3 class="section-title">入库状态</h3>
          <div class="overview-progress" v-for="item in breakdown" :key="item.key">
            <button class="overview-status" @click="openStatus(item.key)" :disabled="!item.count">
              <span><i :class="item.key" aria-hidden="true"></i>{{ item.label }}</span><strong>{{ item.count }} 篇</strong>
            </button>
            <div class="progress" aria-hidden="true"><i :class="item.key" :style="{width: item.percent + '%'}"></i></div>
          </div>
        </section>
        <section class="card card-pad">
          <h3 class="section-title">推荐问题</h3>
          <div class="overview-questions" v-if="questions.length">
            <button class="overview-question" v-for="question in questions" :key="question" @click="askQuestion(question)">
              <span>{{ question }}</span><span aria-hidden="true">↗</span>
            </button>
          </div>
          <p v-else class="overview-empty">{{ counts.ready ? '暂无推荐问题，可以在文献问答中直接提问。' : '文献入库后，这里会显示可追问的问题。' }}</p>
        </section>
      </div>
      <section class="overview-recent">
        <div class="overview-section-head">
          <h3>最近添加的文献</h3>
          <button class="btn sm ghost" @click="go('library')">查看文献库 <span aria-hidden="true">→</span></button>
        </div>
        <div class="overview-docs" v-if="recent.length">
          <button type="button" class="card doc-card overview-doc" v-for="doc in recent" :key="doc.id" @click="openDoc(doc)">
            <span class="overview-doc-meta">
              <span>{{ doc.collection || '未分类' }}</span><StatusTag :doc="doc" />
            </span>
            <strong class="t" :title="doc.title || doc.filename">{{ doc.title || doc.filename }}</strong>
            <span class="overview-doc-foot">
              <span>{{ doc.year ? doc.year + ' 年发表' : fmtDate(doc.created_at, true) }}</span>
              <span v-if="doc.page_count">{{ doc.page_count }} 页</span>
            </span>
          </button>
        </div>
        <div class="card card-pad overview-empty" v-else>{{ state.stats ? '暂无文献。上传论文后可在这里打开最近添加的文献。' : '正在加载文献概览…' }}</div>
      </section>
      <details class="card overview-tech">
        <summary>技术栈 <span>{{ state.meta?.llm?.label }}</span></summary>
        <dl class="tech-stack">
          <div><dt>前端</dt><dd>Vue 3 · Marked · DOMPurify</dd></div>
          <div><dt>后端</dt><dd>Python · FastAPI · Uvicorn</dd></div>
          <div><dt>存储与检索</dt><dd>SQLite / FTS5 · BM25 · NumPy · RRF</dd></div>
          <div><dt>文献解析</dt><dd>pdfplumber · pypdf · PDFium · python-docx</dd></div>
          <div><dt>文献问答</dt><dd>RAG · SSE · {{ state.meta?.llm?.label }}</dd></div>
        </dl>
      </details>
    </div>`,
  };

  const LibraryView = {
    components: { DocCard },
    setup() {
      return { state, canManageLibrary, fmtDate, handleFiles, pickFiles, dropOver, dropLeave, dropFiles, setDocFilter, resetDocFilters, loadDocs, fmtBytes };
    },
    computed: {
      f() { return state.filters; },
      hasFilter() { return !!(state.docs.category || state.docs.q || state.docs.status || state.docs.collection || state.docs.tag || state.docs.year || state.docs.docType || state.docs.favorite || state.docs.archived || state.docs.sort !== "created_desc"); },
    },
    template: `
    <div>
      <div class="card card-pad library-upload">
        <div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:10px">
          <div>
            <h3 style="margin:0 0 3px;font-size:16px">文献库</h3>
            <div class="muted small">支持 PDF / DOCX / TXT / Markdown，上传后自动解析目录、分块并生成摘要。</div>
          </div>
          <div class="row" v-if="canManageLibrary()">
            <button class="btn primary" @click="pickFiles" :disabled="state.uploading">
              <span v-if="state.uploading" class="spinner"></span> 上传文献
            </button>
          </div>
        </div>
        <div v-if="canManageLibrary()" class="dropzone" style="margin-top:14px" @dragover.prevent="dropOver" @dragleave="dropLeave" @drop.prevent="dropFiles" @click="pickFiles">
          拖拽文件到这里，或点击选择文件（可多选，单文件不超过 {{ state.meta ? state.meta.max_upload_mb : 120 }} MB）
        </div>
        <input id="file-input" type="file" multiple accept=".pdf,.docx,.txt,.md" style="display:none" @change="handleFiles($event.target.files); $event.target.value=''" />
        <div class="upload-list" v-if="state.uploads.length">
          <div class="upload-item" v-for="u in state.uploads" :key="u.jobId || u.filename">
            <span class="name">{{ u.title || u.filename }}</span>
            <div class="bar progress"><i :style="{width: (u.progress||0) + '%'}"></i></div>
            <span class="tiny" :class="u.status==='failed' ? 'tag err' : 'muted'">{{ u.status === 'done' ? '完成' : (u.error || u.stage || u.status) }}</span>
          </div>
        </div>
      </div>

      <details class="card library-location" v-if="state.docs.storage">
        <summary><strong>本地数据库 · {{ state.docs.storage.engine }}</strong><code>{{ state.docs.storage.database }}</code></summary>
        <dl class="library-storage">
          <dt>原件保存目录</dt><dd><code>{{ state.docs.storage.originals }}</code></dd>
        </dl>
      </details>

      <div class="toolbar">
        <div class="search">
          <span class="ico">⌕</span>
          <input :value="state.docs.q" @keyup.enter="setDocFilter('q', $event.target.value)" @change="setDocFilter('q', $event.target.value)" placeholder="按标题、作者、关键词过滤…" />
        </div>
        <select :value="state.docs.status" @change="setDocFilter('status', $event.target.value)">
          <option value="">全部状态</option>
          <option value="ready">已入库</option>
          <option value="processing">处理中</option>
          <option value="queued">排队中</option>
          <option value="failed">失败</option>
        </select>
        <select aria-label="研究分类" :value="state.docs.category" @change="setDocFilter('category', $event.target.value)">
          <option value="">全部研究分类</option><option v-for="c in f.categories" :key="c.name" :value="c.name">{{ c.name }} · {{ c.count }}</option>
        </select>
        <select :value="state.docs.collection" @change="setDocFilter('collection', $event.target.value)">
          <option value="">全部文库</option>
          <option v-for="c in f.collections" :key="c.name || c" :value="c.name || c">{{ c.name || c }}<template v-if="c.count"> · {{ c.count }}</template></option>
        </select>
        <select :value="state.docs.tag" @change="setDocFilter('tag', $event.target.value)">
          <option value="">全部标签</option>
          <option v-for="t in f.tags" :key="t.name || t.tag || t" :value="t.name || t.tag || t">{{ t.name || t.tag || t }}</option>
        </select>
        <select :value="state.docs.sort" @change="setDocFilter('sort', $event.target.value)">
          <option value="created_desc">最新入库</option>
          <option value="created_asc">最早入库</option>
          <option value="title_asc">标题排序</option>
          <option value="year_desc">年份排序</option>
        </select>
        <button class="btn" :class="{primary: state.docs.favorite}" :aria-pressed="state.docs.favorite" @click="setDocFilter('favorite', !state.docs.favorite)">收藏</button>
        <button class="btn" :class="{primary: state.docs.archived}" :aria-pressed="state.docs.archived" @click="setDocFilter('archived', !state.docs.archived)">归档</button>
        <button class="btn" v-if="hasFilter" @click="resetDocFilters">清除</button>
        <span class="muted small" style="margin-left:auto">共 {{ state.docs.total }} 篇</span>
      </div>

      <div v-if="state.docs.loading && !state.docs.items.length" class="empty"><span class="spinner"></span> 正在加载文献…</div>
      <div class="doc-grid" v-else-if="state.docs.items.length">
        <DocCard v-for="d in state.docs.items" :key="d.id" :doc="d" />
      </div>
      <div class="empty card" v-else>
        <div class="big">◌</div>
        <div v-if="hasFilter">没有符合条件的文献，试试清除筛选。</div>
        <div v-else>文献库还是空的。上传论文后即可生成摘要、检索和问答。</div>
      </div>

      <div class="pager" v-if="state.docs.pages > 1">
        <button class="btn sm" :disabled="state.docs.page <= 1" @click="setDocFilter('page', state.docs.page - 1)">上一页</button>
        <span>第 {{ state.docs.page }} / {{ state.docs.pages }} 页</span>
        <button class="btn sm" :disabled="state.docs.page >= state.docs.pages" @click="setDocFilter('page', state.docs.page + 1)">下一页</button>
      </div>
    </div>`,
  };
  /* ================= 文献详情 ================= */
  const CARD_LABELS = {
    research_question: "研究问题", question: "研究问题",
    method: "研究方法", methods: "研究方法", methodology: "研究方法",
    data: "数据与样本", dataset: "数据与样本", sample: "数据与样本",
    findings: "主要发现", finding: "主要发现", results: "主要发现",
    conclusion: "结论", conclusions: "结论",
    contribution: "主要贡献", contributions: "主要贡献",
    limitations: "局限性", limitation: "局限性",
    keywords: "关键词", innovation: "创新点",
  };

  const DocDetailView = {
    components: { StatusTag },
    setup() {
      return {
        state, fmtDate, fmtBytes, renderMd, arr, authorsText, pct,
        switchDocTab, loadChunks, saveDocMeta, toggleFavorite, docAction, exportDoc, docFile, go, openDoc,
        askFromDoc, copyText, canManageLibrary, loadFigures,
      };
    },
    computed: {
      doc() { return state.doc; },
      card() {
        const c = (this.doc && this.doc.summary_json && this.doc.summary_json.card) || this.doc && this.doc.summary_card || null;
        if (!c || typeof c !== "object") return [];
        return Object.keys(c).map((k) => ({ key: k, label: CARD_LABELS[k] || k, value: typeof c[k] === "object" ? JSON.stringify(c[k], null, 1) : String(c[k]) })).filter((x) => x.value && x.value.trim() && x.value !== "null");
      },
      suggested() {
        const sj = (this.doc && this.doc.summary_json) || {};
        return sj.suggested_questions || sj.questions || [];
      },
      toc() { return (this.doc && this.doc.toc) || []; },
      warnings() { return (this.doc && this.doc.meta && this.doc.meta.warnings) || []; },
      pageSrc() {
        if (!this.doc) return "";
        const width = state.pageZoom > 150 ? 4200 : state.pageZoom > 100 ? 3200 : 2200;
        return "/api/documents/" + this.doc.id + "/page/" + state.pageNo + "?w=" + width;
      },
      isPdf() { return /\.pdf$/i.test(this.doc?.filename || ""); },
      canAsk() { return this.doc && this.doc.status === "ready" && this.doc.allow_retrieval && !this.doc.archived; },
    },
    methods: {
      setTab(t) { switchDocTab(t); },
      openEdit() {
        const doc = this.doc;
        state.edit = {
          open: true, title: doc.title, authors: arr(doc.authors).join("、"),
          year: doc.year ?? "", venue: doc.venue, doi: doc.doi,
          autoCategories: !doc.categories_manual, categories: arr(doc.categories).join(", "), collection: doc.collection, tags: arr(doc.tags).join(", "),
          confidentiality: doc.confidentiality, archived: doc.archived, allow_retrieval: doc.allow_retrieval,
        };
      },
      goToc(item) { state.pageNo = item.page || 1; switchDocTab("viewer"); },
      setPage(p) {
        const n = Math.max(1, Math.min(Math.trunc(Number(p)) || 1, (this.doc && this.doc.page_count) || 1));
        state.pageNo = n;
      },
      openFigure(figure) {
        this.setPage(figure.page);
        switchDocTab("viewer");
      },
      ask(q) { askFromDoc(q); },
      copySummary() { copyText(this.doc.summary || ""); },
    },
    template: `
    <div v-if="state.docLoading && !doc" class="empty"><span class="spinner"></span> 正在加载文献…</div>
    <div v-else-if="!doc" class="empty card">
      <div class="big">⚠</div><div>文献不存在或已被删除。</div>
      <button class="btn" style="margin-top:12px" @click="go('library')">返回文献库</button>
    </div>
    <div class="stack" v-else>
      <div class="row" style="gap:10px">
        <button class="btn ghost sm" @click="go('library')">← 文献库</button>
        <span class="muted small" v-if="doc.collection">{{ doc.collection }}</span>
        <span class="muted small" v-if="doc.created_at">入库于 {{ fmtDate(doc.created_at, true) }}</span>
      </div>

      <div class="card card-pad">
        <div class="detail-head">
          <div class="grow">
            <div class="row wrap" style="margin-bottom:6px">
              <StatusTag :doc="doc" />
              <span class="tag" v-if="doc.doc_type">{{ doc.doc_type }}</span>
              <span class="tag" v-if="doc.confidentiality === 'secret'" style="background:#fdeeee;color:#c33">内部机密</span>
              <span class="tag brand" v-if="doc.year">{{ doc.year }}</span>
              <span class="tag" v-if="doc.favorite">★ 已收藏</span>
            </div>
            <h2>{{ doc.title || doc.filename }}</h2>
            <div class="muted small" v-if="doc.authors && doc.authors.length">{{ authorsText(doc.authors) }}</div>
            <div class="muted small" v-if="doc.venue">{{ doc.venue }}<span v-if="doc.page_count"> · {{ doc.page_count }} 页</span></div>
            <div class="row wrap" style="margin-top:8px">
              <span class="tag" v-for="t in arr(doc.tags)" :key="t">{{ t }}</span>
              <span class="tag" v-for="k in arr(doc.keywords).slice(0,6)" :key="'k'+k" style="background:#f2f4fb">{{ k }}</span>
            </div>
          </div>
          <div class="stack" style="gap:8px;min-width:190px">
            <button class="btn primary" @click="ask('请总结这篇文献的研究问题、方法与主要结论。')" :disabled="!canAsk">基于本文提问</button>
            <div class="row" v-if="canManageLibrary()">
              <button class="btn sm grow" @click="toggleFavorite(doc)">{{ doc.favorite ? '★ 取消收藏' : '☆ 收藏' }}</button>
              <button class="btn sm grow" @click="openEdit">编辑信息</button>
            </div>
            <div class="row">
              <button class="btn sm grow" @click="docFile(doc, false)">原文</button>
              <button class="btn sm grow" @click="exportDoc('md')">MD</button>
              <button class="btn sm grow" @click="exportDoc('docx')">DOCX</button>
            </div>
            <div class="row wrap" v-if="canManageLibrary()">
              <button class="btn sm grow" @click="docAction(doc, 'reindex')" :disabled="doc.status !== 'ready'">重建向量</button>
              <button class="btn sm grow" @click="docAction(doc, 'refresh-summary')" :disabled="doc.status !== 'ready'">重生成摘要</button>
              <button class="btn sm danger grow" @click="docAction(doc, 'delete')">删除</button>
            </div>
            <button class="btn sm" v-if="canManageLibrary() && doc.status === 'failed'" @click="docAction(doc, 'retry')">重试解析</button>
            <div class="progress" v-if="doc.status === 'processing' || doc.status === 'queued'" style="margin-top:2px"><i :style="{width:(doc.progress||0)+'%'}"></i></div>
            <div class="tiny muted" v-if="doc.status === 'processing' || doc.status === 'queued'">{{ doc.stage }} · {{ doc.progress || 0 }}%</div>
            <div class="tag err" v-if="doc.status === 'failed'">{{ doc.error || '解析失败' }}</div>
          </div>
        </div>
      </div>

      <div class="tabs">
        <button class="tab" :class="{active: state.docTab==='summary'}" @click="setTab('summary')">AI 摘要</button>
        <button class="tab" :class="{active: state.docTab==='toc'}" @click="setTab('toc')">目录 <span class="muted">({{ toc.length }})</span></button>
        <button class="tab" :class="{active: state.docTab==='chunks'}" @click="setTab('chunks')">知识片段</button>
        <button class="tab" :class="{active: state.docTab==='viewer'}" @click="setTab('viewer')">原文</button>
      </div>

      <div v-if="state.docTab==='summary'" class="grid-2" style="align-items:start">
        <section v-if="isPdf && state.figures.docId === doc.id" class="card card-pad figure-section">
          <h4 class="section-title">关键图片</h4>
          <div v-if="state.figures.loading" class="muted small"><span class="spinner"></span> 正在识别原文图注…</div>
          <div v-else-if="state.figures.error" class="row wrap small">
            <span>{{ state.figures.error }}</span>
            <button class="btn sm" @click="loadFigures(true)">重试</button>
          </div>
          <div v-else-if="!state.figures.items.length" class="muted small">未找到可定位的编号图注。</div>
          <div v-else class="figure-grid">
            <figure v-for="figure in state.figures.items" :key="figure.id">
              <a :href="figure.image_url" target="_blank" rel="noopener" :aria-label="figure.caption">
                <img :src="figure.image_url" :alt="figure.caption" loading="lazy" />
              </a>
              <figcaption>{{ figure.caption }}</figcaption>
              <button class="btn sm" @click="openFigure(figure)">原文第 {{ figure.page }} 页<template v-if="!figure.region"> · 整页预览</template></button>
            </figure>
          </div>
        </section>
        <div class="card card-pad">
          <div class="row" style="justify-content:space-between;margin-bottom:10px">
            <h4 class="section-title" style="margin:0">结构化摘要</h4>
            <div class="row">
              <span class="tag brand" v-if="doc.llm_model">{{ doc.llm_model }}</span>
              <button class="icon-btn" title="复制摘要" @click="copySummary">⧉</button>
            </div>
          </div>
          <div class="md" v-if="doc.summary" v-html="renderMd(doc.summary)"></div>
          <div class="empty" v-else><div class="big">◌</div>{{ doc.status === 'ready' ? '暂无摘要' : '解析完成后自动生成摘要' }}</div>
          <div class="divider" v-if="suggested.length"></div>
          <div v-if="suggested.length">
            <div class="section-title">可以继续问</div>
            <div class="suggests">
              <button class="chip" v-for="q in suggested" :key="q" @click="ask(q)">{{ q }}</button>
            </div>
          </div>
        </div>
        <div class="stack">
          <div class="card card-pad" v-if="card.length">
            <h4 class="section-title">文献卡片</h4>
            <div class="stack" style="gap:10px">
              <div v-for="c in card" :key="c.key">
                <div class="tiny muted" style="text-transform:uppercase;letter-spacing:.6px">{{ c.label }}</div>
                <div style="font-size:13px;color:var(--text-2);white-space:pre-wrap">{{ c.value }}</div>
              </div>
            </div>
          </div>
          <div class="card card-pad" v-if="doc.abstract">
            <h4 class="section-title">原文摘要</h4>
            <div class="small" style="color:var(--text-2);white-space:pre-wrap;line-height:1.75">{{ doc.abstract }}</div>
          </div>
          <div class="card card-pad" v-if="warnings.length">
            <h4 class="section-title">解析提示</h4>
            <ul style="margin:0;padding-left:18px;font-size:12.5px;color:var(--warn)">
              <li v-for="(w,i) in warnings" :key="i">{{ w }}</li>
            </ul>
          </div>
        </div>
      </div>

      <div v-else-if="state.docTab==='toc'" class="card card-pad">
        <div class="row" style="justify-content:space-between;margin-bottom:8px">
          <h4 class="section-title" style="margin:0">目录</h4>
          <span class="muted small">{{ toc.length }} 个条目 · 点击跳转原文</span>
        </div>
        <ul class="toc-tree" v-if="toc.length">
          <li class="toc-item" v-for="(t,i) in toc" :key="i" :style="{paddingLeft: ((t.level||1)-1)*18 + 'px'}" @click="goToc(t)" style="cursor:pointer">
            <span>{{ t.title }}</span><span class="pg" v-if="t.page">p.{{ t.page }}</span>
          </li>
        </ul>
        <div class="empty" v-else>未识别到目录结构。系统会在解析时用字号、编号与标题样式推断层级。</div>
      </div>

      <div v-else-if="state.docTab==='chunks'" class="card card-pad">
        <div class="row" style="justify-content:space-between;margin-bottom:12px">
          <h4 class="section-title" style="margin:0">知识片段 <span class="muted">共 {{ state.chunks.total }} 段</span></h4>
          <span class="muted small">检索时命中的最小单元，携带页码与所属章节</span>
        </div>
        <div v-if="state.chunks.loading" class="empty"><span class="spinner"></span> 加载中…</div>
        <template v-else>
          <div class="chunk-item" v-for="c in state.chunks.items" :key="c.id">
            <div class="ch-meta">
              <span class="tag">p.{{ c.page }}<template v-if="c.page_end && c.page_end !== c.page">–{{ c.page_end }}</template></span>
              <span v-if="c.section" style="max-width:60%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ c.section }}</span>
              <span class="muted" style="margin-left:auto">{{ c.tokens }} tokens</span>
            </div>
            <div class="ch-text">{{ c.text }}</div>
          </div>
          <div class="empty" v-if="!state.chunks.items.length">尚未生成知识片段。</div>
          <div class="pager" v-if="state.chunks.pages > 1">
            <button class="btn sm" :disabled="state.chunks.page <= 1" @click="loadChunks(state.chunks.page - 1)">上一页</button>
            <span>{{ state.chunks.page }} / {{ state.chunks.pages }}</span>
            <button class="btn sm" :disabled="state.chunks.page >= state.chunks.pages" @click="loadChunks(state.chunks.page + 1)">下一页</button>
          </div>
        </template>
      </div>

      <div v-else class="card card-pad">
        <div v-if="!isPdf" class="card card-pad">
          <button class="btn" @click="docFile(doc, false)">打开原件</button>
        </div>
        <div v-else class="viewer">
          <div class="ctrl">
            <button class="btn sm" :disabled="state.pageNo <= 1" @click="setPage(state.pageNo - 1)">← 上一页</button>
            <input style="width:76px;text-align:center" :value="state.pageNo" @change="setPage($event.target.value)" />
            <span class="muted small">/ {{ doc.page_count || '?' }}</span>
            <button class="btn sm" :disabled="doc.page_count && state.pageNo >= doc.page_count" @click="setPage(state.pageNo + 1)">下一页 →</button>
            <select style="width:auto" v-model.number="state.pageZoom" aria-label="原文缩放">
              <option :value="100">适合宽度</option>
              <option :value="125">125%</option>
              <option :value="150">150%</option>
              <option :value="200">200%</option>
            </select>
            <a class="btn sm" :href="'/api/documents/' + doc.id + '/file#page=' + state.pageNo" target="_blank" rel="noopener">打开原始 PDF</a>
          </div>
          <div class="pages" :key="state.pageNo" tabindex="0" aria-label="原文页面">
            <img :src="pageSrc" :alt="'第 ' + state.pageNo + ' 页'" :style="{width: state.pageZoom + '%'}" />
          </div>
        </div>
      </div>

      <div class="modal-mask" v-if="state.edit.open" @click.self="state.edit.open = false">
        <div class="modal" style="max-width:460px">
          <h3>编辑文献信息</h3>
          <label class="field"><span>标题</span><input v-model="state.edit.title" /></label>
          <label class="field"><span>作者</span><input v-model="state.edit.authors" placeholder="多位作者用顿号分隔" /></label>
          <label class="field"><span>年份</span><input type="number" v-model="state.edit.year" /></label>
          <label class="field"><span>期刊或会议</span><input v-model="state.edit.venue" /></label>
          <label class="field"><span>DOI</span><input v-model="state.edit.doi" /></label>
          <label class="field"><span>研究分类</span><input v-model="state.edit.categories" :disabled="state.edit.autoCategories" placeholder="眼底, 图像修复, 医学图像" /></label>
          <label><input type="checkbox" v-model="state.edit.autoCategories" /> 按题名、摘要与关键词自动分类</label>
          <label class="field"><span>所属文库</span><input v-model="state.edit.collection" placeholder="例如：眼底影像" /></label>
          <label class="field"><span>标签</span><input v-model="state.edit.tags" placeholder="例如：低照度, 图像修复" /></label>
          <label class="field"><span>密级</span>
            <select v-model="state.edit.confidentiality">
              <option value="public">公开</option>
              <option value="internal">内部</option>
              <option value="secret">机密</option>
            </select>
          </label>
          <label><input type="checkbox" v-model="state.edit.archived" /> 归档文献</label>
          <label><input type="checkbox" v-model="state.edit.allow_retrieval" /> 允许检索与问答引用</label>
          <div class="row" style="justify-content:flex-end">
            <button class="btn" @click="state.edit.open = false">取消</button>
            <button class="btn primary" @click="saveDocMeta">保存</button>
          </div>
        </div>
      </div>
    </div>`,
  };

  /* ================= 检索 ================= */
  const SearchView = {
    setup() {
      return { state, askSearchHit, runSearch, expandQuery, openDoc, pct, fmtDate, arr, authorsText };
    },
    computed: {
      s() { return state.search; },
      result() { return state.search.result; },
      chunks() { return (state.search.result && state.search.result.chunks) || []; },
      docs() { return (state.search.result && state.search.result.docs) || {}; },
      confidence() { return state.search.result ? state.search.result.confidence : 0; },
      relatedDocs() { return (state.search.expand && state.search.expand.related_docs) || []; },
      expanded() { return state.search.expand || null; },
      f() { return state.filters; },
    },
    methods: {
      submit(q) { runSearch(q); },
      useQuery(q) { state.search.q = q; runSearch(q); },
      openDoc, expandQuery,
      titleOf(docId) {
        const d = this.docs[docId];
        return d ? (d.title || d.filename) : docId;
      },
      docOf(docId) { return this.docs[docId] || {}; },
      rel(c) {
        const list = this.chunks;
        const mx = list.reduce((a, b) => Math.max(a, b.score || 0), 0) || 1;
        return (c.score || 0) / mx;
      },
    },
    template: `
    <div class="stack">
      <div class="card search-hero">
        <div class="big-search">
          <input v-model="state.search.q" placeholder="输入关键词、研究问题或一句描述，例如：频率提示对眼底图像复原的影响" @keyup.enter="submit()" />
          <button class="btn primary lg" @click="submit()" :disabled="state.search.loading">
            <span v-if="state.search.loading" class="spinner"></span> 检索
          </button>
        </div>
        <div class="row wrap" style="margin-top:12px">
          <span class="muted small">检索方式</span>
          <button class="chip" :class="{active: state.search.mode==='hybrid'}" @click="state.search.mode='hybrid'; state.search.q && submit()">混合（推荐）</button>
          <button class="chip" :class="{active: state.search.mode==='keyword'}" @click="state.search.mode='keyword'; state.search.q && submit()">关键词 BM25</button>
          <button class="chip" :class="{active: state.search.mode==='vector'}" @click="state.search.mode='vector'; state.search.q && submit()">语义向量</button>
          <span class="spacer grow"></span>
          <select aria-label="检索分类" style="width:auto" v-model="s.category" @change="s.q && submit()">
            <option value="">全部研究分类</option><option v-for="c in f.categories" :value="c.name" :key="c.name">{{ c.name }}</option>
          </select>
          <select style="width:auto" v-model="state.search.collection" @change="state.search.q && submit()">
            <option value="">全部文库</option>
            <option v-for="c in f.collections" :key="c.name || c" :value="c.name || c">{{ c.name || c }}</option>
          </select>
          <select style="width:auto" v-model="state.search.tag" @change="state.search.q && submit()">
            <option value="">全部标签</option>
            <option v-for="t in f.tags" :key="t.name || t.tag || t" :value="t.name || t.tag || t">{{ t.name || t.tag || t }}</option>
          </select>
          <button class="btn sm" @click="expandQuery" :disabled="state.search.expanding">
            <span v-if="state.search.expanding" class="spinner"></span> AI 联想
          </button>
        </div>
      </div>

      <div class="card card-pad" v-if="state.search.expand">
        <div class="row" style="justify-content:space-between">
          <h4 class="section-title" style="margin:0">联想与扩展 <span class="muted">让 AI 帮你找同义表达与相关文献</span></h4>
          <button class="icon-btn" @click="state.search.expand = null">×</button>
        </div>
        <div style="margin-top:6px" v-if="expanded.queries && expanded.queries.length">
          <div class="tiny muted">扩展检索式</div>
          <div class="row wrap" style="margin-top:5px">
            <button class="chip" v-for="q in expanded.queries" :key="q" @click="useQuery(q)">{{ q }}</button>
          </div>
        </div>
        <div style="margin-top:10px" v-if="expanded.keywords && expanded.keywords.length">
          <div class="tiny muted">相关概念</div>
          <div class="row wrap" style="margin-top:5px">
            <span class="tag brand" v-for="k in expanded.keywords" :key="k">{{ k }}</span>
          </div>
        </div>
        <div style="margin-top:10px" v-if="relatedDocs.length">
          <div class="tiny muted">可能相关的文献</div>
          <div style="margin-top:4px">
            <div class="related-doc" v-for="d in relatedDocs" :key="d.id" @click="openDoc(d)">
              <div class="grow">
                <div class="t">{{ d.title }}</div>
                <div class="m">{{ d.year }} · {{ d.venue }} · 相关文献</div>
              </div>
            </div>
          </div>
        </div>
        <div class="muted small" v-if="!(expanded.queries||[]).length && !(expanded.keywords||[]).length">AI 没有给出额外联想，试试更具体的主题词。</div>
      </div>

      <div v-if="state.search.loading" class="empty card"><span class="spinner"></span> 正在检索…</div>

      <template v-else-if="result">
        <div class="row" style="justify-content:space-between">
          <div class="muted small">
            命中 {{ chunks.length }} 个片段 · 检索匹配度 {{ Math.round(confidence*100) }}% · 耗时 {{ state.search.elapsed }} ms
            <span v-if="result.empty_reason" class="tag warn" style="margin-left:6px">{{ result.empty_reason }}</span>
          </div>
          <div class="row wrap" v-if="result.terms && result.terms.length">
            <span class="tiny muted">查询词：</span>
            <span class="tag" v-for="t in result.terms.slice(0,8)" :key="t">{{ t }}</span>
          </div>
        </div>
        <div class="card card-pad" v-if="!chunks.length">
          <div class="empty"><div class="big">◌</div><div>没有找到相关内容。</div>
            <div class="muted small" style="margin-top:6px">可以换个说法、减少筛选条件，或点击「AI 联想」扩展检索式。</div>
          </div>
        </div>
        <div class="result" v-for="(c,i) in chunks" :key="c.chunk_id || i">
          <div class="r-head">
            <span class="tag brand">{{ i+1 }}</span>
            <a class="r-title" href="javascript:void(0)" @click="openDoc(c.doc_id || c.docId, c.page)">{{ c.doc_title || c.title || titleOf(c.doc_id) }}</a>
            <span class="tag" v-if="c.doc_year">{{ c.doc_year }}</span>
            <span class="tag">p.{{ c.page }}<template v-if="c.page_end && c.page_end !== c.page">–{{ c.page_end }}</template></span>
            <span class="tag" v-if="c.section" style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ c.section }}</span>
            <span class="score-pill">
              <span class="bar"><i :style="{width: pct(rel(c)) + '%'}"></i></span>{{ Math.round(rel(c)*100) }}%
            </span>
          </div>
          <div class="r-text" v-html="c.snippet"></div>
          <div class="row" style="margin-top:6px">
            <button class="btn sm ghost" @click="openDoc(c.doc_id || c.docId, c.page)">打开原文第 {{ c.page }} 页</button>
            <button class="btn sm ghost" @click="askSearchHit(c)">以此提问</button>
          </div>
        </div>
      </template>

      <div v-else class="card card-pad">
        <div class="empty" style="padding:26px 10px">
          <div class="big">⌕</div>
          <div>输入关键词开始检索。系统会同时执行 BM25 关键词匹配与向量语义召回，并用 RRF 融合排序。</div>
          <div class="muted small" style="margin-top:8px">不确定怎么问？点「AI 联想」，会把你的关键词扩展成同义检索式，并推荐相关文献。</div>
        </div>
        <div class="divider"></div>
        <div class="section-title">推荐检索</div>
        <div class="row wrap">
          <button class="chip" v-for="q in ['眼底图像 修复 评价','弱光增强 病灶保真','跨设备 泛化 评估','视网膜 筛查 阅片']" :key="q" @click="useQuery(q)">{{ q }}</button>
        </div>
      </div>
    </div>`,
  };

  /* ================= 问答 ================= */
  const ChatMessage = {
    props: { m: { type: Object, required: true } },
    setup() {
      return { renderMd, fmtDate, copyText, useEvidence, openDoc, pct };
    },
    computed: {
      maxEv() { return (this.m.evidence || []).reduce((a, b) => Math.max(a, b.score || 0), 0) || 1; },
      relEv() { return (s) => Math.round(((s || 0) / this.maxEv) * 100); },
    },
    methods: {
      onCite(e) { handleCiteClick(e); },
      citeLabel(c) { return c.title || c.doc_title || c.doc_id; },
      openCitation(c) { if (c.doc_id) openDoc(c.doc_id, c.page); },
    },
    template: `
    <div class="msg" :class="m.role">
      <div class="avatar">{{ m.role === 'user' ? '我' : '枢' }}</div>
      <div class="body">
        <div class="who">
          <span>{{ m.role === 'user' ? '你' : '文枢' }}</span>
          <span v-if="m.role === 'assistant' && m.demo" class="tag warn">演示回答</span>
          <span v-if="m.role === 'assistant' && m.model" class="tag">{{ m.model }}</span>
          <span v-if="m.latency_ms" class="muted tiny">{{ (m.latency_ms/1000).toFixed(1) }}s</span>
          <button class="icon-btn" style="margin-left:auto" v-if="m.role === 'assistant' && m.content" @click="copyText(m.content)" title="复制">⧉</button>
        </div>
        <div class="refuse" v-if="m.refused">知识库中没有足够的依据回答这个问题。请补充相关文献，或换一种问法。</div>
        <div class="bubble md" v-if="m.role === 'assistant' && m.content" @click="onCite" v-html="renderMd(m.content)"></div>
        <div class="bubble" v-else-if="m.role === 'user'">{{ m.content }}</div>
        <div v-if="m.streaming" class="muted small" style="margin-top:6px"><span class="spinner"></span> 正在基于文献生成…</div>
        <div v-if="m.error" class="tag err" style="margin-top:8px">{{ m.error }}</div>
        <div class="row wrap" v-if="m.citations && m.citations.length" style="margin-top:8px">
          <span class="tiny muted">引用：</span>
          <button class="tag brand" v-for="c in m.citations" :key="(c.index||0)+'-'+(c.doc_id||'')" @click="openCitation(c)" style="cursor:pointer;border:0">
            [{{ c.index }}] {{ citeLabel(c) }}<template v-if="c.page"> · p.{{ c.page }}</template>
          </button>
        </div>
        <details class="evidence" v-if="m.evidence && m.evidence.length">
          <summary>查看依据片段（{{ m.evidence.length }} 条，置信度 {{ Math.round((m.confidence||0)*100) }}%）</summary>
          <div class="ev-list">
            <div class="ev" v-for="ev in m.evidence" :key="ev.index" @click="openDoc(ev.doc_id, ev.page)">
              <div class="ev-h">
                <span class="idx">{{ ev.index }}</span>
                <span>{{ ev.title }}</span>
                <span>p.{{ ev.page }}</span>
                <span v-if="ev.section" style="max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ ev.section }}</span>
                <span style="margin-left:auto">{{ relEv(ev.score) }}%</span>
              </div>
              <div class="ev-t">{{ ev.text }}</div>
            </div>
          </div>
        </details>
      </div>
    </div>`,
  };

  const ChatView = {
    components: { ChatMessage },
    setup() {
      return {
        state, sendChat, stopChat, startNewChat, openConversation, deleteConversation, askQuestion,
        copyText, loadSuggestions, fmtDate,
      };
    },
    computed: {
      c() { return state.chat; },
      convs() { return state.chat.conversations; },
      hasMessages() { return state.chat.messages.length > 0; },
      suggestions() {
        const s = state.chat.suggestions || [];
        return s.slice(0, 6);
      },
      scopeLabel() {
        if (state.chat.docScope) return "当前文献";
        return [state.chat.collection, state.chat.category].filter(Boolean).join(" · ") || "全部文献";
      },
    },
    methods: {
      send() { sendChat(); },
      pick(q) { state.chat.question = q; sendChat(); },
      newChat() { startNewChat(true); },
      clearScope() { state.chat.focusChunk = ""; state.chat.docTitle = ""; state.chat.docScope = null; state.chat.collection = ""; },
      convTime(c) { return fmtDate(c.updated_at || c.created_at, true); },
    },
    template: `
    <div class="chat-layout">
      <div class="card conv-list">
        <button class="btn primary sm" style="width:100%;margin-bottom:8px" @click="newChat">＋ 新对话</button>
        <div class="conv-item" v-for="cv in convs" :key="cv.id" :class="{active: cv.id === c.conversationId}" @click="openConversation(cv.id)">
          <span class="ttl">{{ cv.title || cv.first_question || '未命名对话' }}</span>
          <span class="tiny muted">{{ cv.message_count || '' }}</span>
          <button class="icon-btn" @click="deleteConversation(cv.id, $event)" title="删除">×</button>
        </div>
        <div class="muted small" style="padding:8px" v-if="!convs.length">还没有对话记录。</div>
      </div>

      <div class="card chat-panel">
        <div class="scope-bar">
          <span>检索范围</span>
          <select v-model="c.analysis" aria-label="分析视角" v-if="c.mode==='answer'">
            <option value="synthesis">证据综述</option><option value="methods">方法评议</option><option value="validation">验证方案</option></select>
          <select v-model="c.category" aria-label="问答分类" :disabled="!!c.docScope"><option value="">全部研究分类</option><option v-for="t in state.filters.categories" :value="t.name" :key="t.name">{{ t.name }}</option></select>
          <select v-model="c.collection" :disabled="!!c.docScope" @change="c.docScope = null">
            <option value="">全部文献</option>
            <option v-for="cc in (state.filters.collections||[])" :key="cc.name || cc" :value="cc.name || cc">{{ cc.name || cc }}</option>
          </select>
          <span class="tag" v-if="c.docScope">《{{ c.docTitle || '当前文献' }}》</span>
          <button class="icon-btn" v-if="c.docScope" @click="clearScope">×</button>
          <span class="grow"></span>
          <span class="mode-chip" style="color:var(--text-2);background:var(--bg-soft)">
            <span class="dot" :style="{background: c.mode === 'compare' ? '#7c3aed' : '#4f6ef7'}"></span>
            {{ c.mode === 'compare' ? '多文献对比' : '单轮问答' }}
          </span>
          <button class="chip" :class="{active: c.mode==='answer'}" @click="c.mode='answer'">问答</button>
          <button class="chip" :class="{active: c.mode==='compare'}" @click="c.mode='compare'">对比</button>
        </div>

        <div class="chat-scroll" id="chat-scroll">
          <div v-if="!hasMessages" class="stack" style="align-items:center;text-align:center;padding:40px 10px">
            <div class="avatar" style="width:48px;height:48px;border-radius:14px;font-size:20px">枢</div>
            <h3 style="margin:2px 0 0;font-size:18px">基于你的文献，回答有出处</h3>
            <p class="muted small" style="max-width:460px;margin:0">我会先检索知识库中的相关片段，再用 DeepSeek 组织答案；每个结论都带 [n] 引用，可点击跳转到原文页码。没有依据时会直接拒答。</p>
            <div class="suggests" style="justify-content:center;max-width:640px" v-if="suggestions.length">
              <button class="chip" v-for="q in suggestions" :key="q" @click="pick(q)">{{ q }}</button>
            </div>
          </div>
          <ChatMessage v-for="(m,i) in c.messages" :key="i" :m="m" />
        </div>

        <div class="composer">
          <div class="box">
            <textarea v-model="c.question" placeholder="基于知识库提问…（Enter 发送，Shift+Enter 换行）" @keydown.enter.exact.prevent="send()"></textarea>
            <div class="ops">
              <span class="tiny muted">{{ c.mode === 'compare' ? '对比模式：会从多篇文献中分别取证' : '答案严格来自知识库，并附页码出处' }}</span>
              <span class="grow"></span>
              <button class="btn sm" v-if="c.streaming" @click="stopChat">停止</button>
              <button class="btn primary" @click="send()" :disabled="c.streaming || !c.question.trim()">
                <span v-if="c.streaming" class="spinner"></span> 发送
              </button>
            </div>
          </div>
          <div class="tiny muted" style="margin-top:6px">{{ state.meta ? state.meta.disclaimer : '' }}</div>
        </div>
      </div>
    </div>`,
  };

  /* ================= 设置 ================= */
  const SettingsView = {
    setup() {
      return {
        state, loadSettings, saveSettings, testLLM, testEmbedding, reindexAll, loadAudit,
        saveStorageDirectory, browseStorageDirectory, inspectStorageDirectory, resetStoragePreview, stopDesktop, restartDesktop,
        fmtDate, fmtBytes, settingType, metaFor,
      };
    },
    computed: {
      s() { return state.settings; },
      groups() { return state.settings.groups; },
      system() { return state.system; },
      audit() { return state.audit; },
      isAdmin() { return !state.meta || !state.meta.auth_enabled || (state.auth.user && state.auth.user.role === "admin"); },
      storagePending() {
        const storage = this.s.storage;
        return storage && !storage.override && (storage.saved || storage.default) !== storage.active;
      },
      storagePreviewText() {
        return {
          ready: "文献库可用",
          new: "可新建空库",
          empty: "现有空库",
          originals_only: "只有原件，文献索引缺失",
          incomplete: "部分原件缺失或大小不符",
          unrelated: "此目录不是文枢文献库",
        }[this.s.storagePreview?.state];
      },
    },
    methods: {
      toggleBool(key) { state.settings.values[key] = !state.settings.values[key]; },
      isBool(key) { return settingType(key) === "bool"; },
      options(key) { return (metaFor(key).options || []); },
      secretSet(key) { const m = metaFor(key); return m && m.set; },
      runAudit() { loadAudit(); },
      save() { saveSettings(); },
    },
    template: `
    <div class="stack settings-page">
      <section class="card storage-panel" v-if="isAdmin && s.storage">
        <header class="storage-heading">
          <div>
            <h3>本地文献库</h3>
            <p>查看当前库，或验证另一个目录后切换。</p>
          </div>
          <span class="tag ok">当前 {{ s.storage.documents }} 篇文献</span>
        </header>
        <div class="storage-grid">
          <div class="storage-current">
            <h4>正在使用</h4>
            <dl>
              <dt>SQLite 数据库</dt><dd><code>{{ s.storage.database }}</code></dd>
              <dt>文献原件</dt><dd><code>{{ s.storage.originals }}</code></dd>
            </dl>
            <a class="btn sm" href="/api/admin/backup?fmt=zip">下载备份 ZIP</a>
          </div>
          <div class="storage-target">
            <h4>切换文献库</h4>
            <div v-if="s.storage.override" class="storage-notice">当前目录由启动环境的 LITVAULT_DATA_DIR 指定。</div>
            <template v-else>
              <label for="storage-data-dir">目标路径</label>
              <div class="storage-path">
                <input id="storage-data-dir" v-model="s.dataDir" :disabled="s.savingStorage || s.browsingStorage" :placeholder="s.storage.default" @input="resetStoragePreview" @keyup.enter="inspectStorageDirectory" />
                <button v-if="s.storage.browse" class="btn" :disabled="s.browsingStorage || s.savingStorage || s.inspectingStorage" @click="browseStorageDirectory">{{ s.browsingStorage ? '选择中…' : '浏览…' }}</button>
              </div>
              <p class="storage-help">可选文献库目录、其中的 files 文件夹或 litvault.db。留空检查项目默认库。</p>
              <div v-if="s.storageError" class="storage-notice problem" role="alert">{{ s.storageError }}</div>
              <div v-if="s.storagePreview" class="storage-notice" role="status" :class="{problem: ['originals_only','incomplete','unrelated'].includes(s.storagePreview.state)}">
                <b>{{ storagePreviewText }}</b>
                <code>{{ s.storagePreview.directory }}</code>
                <span>登记 {{ s.storagePreview.documents }} 篇 · 匹配 {{ s.storagePreview.matched }} 个原件<template v-if="s.storagePreview.unregistered"> · 未登记 {{ s.storagePreview.unregistered }} 个文件</template></span>
                <span v-if="s.storagePreview.state === 'originals_only'">请恢复完整备份，或补齐与这些原件匹配的 litvault.db。</span>
                <span v-if="s.storagePreview.state === 'incomplete'">请补齐原件后重新检查。</span>
              </div>
              <div class="row wrap storage-actions">
                <button class="btn" :class="{primary: !s.storagePreview}" :disabled="s.inspectingStorage || s.savingStorage || s.browsingStorage" @click="inspectStorageDirectory">{{ s.inspectingStorage ? '检查中…' : '检查目录' }}</button>
                <button v-if="s.storagePreview?.state === 'ready'" class="btn primary" :disabled="s.savingStorage || s.browsingStorage" @click="saveStorageDirectory(false)">保存并在下次启动使用</button>
                <button v-if="['new','empty'].includes(s.storagePreview?.state)" class="btn" :disabled="s.savingStorage || s.browsingStorage" @click="saveStorageDirectory(true)">使用空库</button>
              </div>
            </template>
          </div>
        </div>
        <footer v-if="storagePending || state.meta?.desktop" class="storage-footer">
          <div v-if="storagePending"><b>待生效</b><code>{{ s.storage.saved || s.storage.default }}</code><span v-if="!state.meta?.desktop_restart">重启服务后生效。</span></div>
          <button v-if="storagePending && state.meta?.desktop_restart" class="btn primary sm" :disabled="s.restartingStorage" @click="restartDesktop">{{ s.restartingStorage ? '重启中…' : '立即重启并切换' }}</button>
          <button v-else-if="state.meta?.desktop" class="btn sm" @click="stopDesktop">停止服务</button>
        </footer>
      </section>
      <div class="card card-pad" v-if="s.llm">
        <div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:10px">
          <div>
            <h3 style="margin:0 0 3px;font-size:16px">模型与检索配置</h3>
            <div class="muted small">
              当前模型 <b>{{ s.llm.label }}</b>
              <span v-if="s.embedding"> · 向量 {{ s.embedding.provider }}<template v-if="s.embedding.dim"> ({{ s.embedding.dim }} 维)</template></span>
            </div>
          </div>
          <div class="row">
            <button class="btn" @click="testLLM" :disabled="s.testing==='llm'">
              <span v-if="s.testing==='llm'" class="spinner"></span> 测试大模型
            </button>
            <button class="btn" @click="testEmbedding" :disabled="s.testing==='embedding'">
              <span v-if="s.testing==='embedding'" class="spinner"></span> 测试向量
            </button>
            <button class="btn primary" @click="save" :disabled="s.saving">
              <span v-if="s.saving" class="spinner"></span> 保存设置
            </button>
          </div>
        </div>
        <div class="tag" :class="s.testResult && s.testResult.ok ? 'ok' : 'err'" v-if="s.testResult" style="margin-top:10px">
          {{ s.testResult.kind === 'llm' ? '大模型' : '向量模型' }}：{{ s.testResult.message || (s.testResult.ok ? '连接成功' : '连接失败') }}
          <template v-if="s.testResult.latency_ms"> · {{ s.testResult.latency_ms }}ms</template>
        </div>
      </div>

      <div class="settings-grid">
        <div class="stack">
          <div class="card card-pad" v-for="g in groups" :key="g.key">
            <h4 class="section-title">{{ g.label }}</h4>
            <div v-for="m in g.items" :key="m.key">
              <div class="set-row">
                <div class="lab">
                  {{ m.label || m.key }}
                  <small v-if="m.help || m.hint">{{ m.help || m.hint }}</small>
                  <small v-else-if="m.key === 'llm.api_key'">留空表示不修改已保存的密钥</small>
                </div>
                <div style="flex:0 0 auto;display:flex;gap:6px;align-items:center">
                  <div class="switch" v-if="isBool(m.key)" :class="{on: !!s.values[m.key]}" @click="toggleBool(m.key)"></div>
                  <select v-else-if="options(m.key).length" v-model="s.values[m.key]" style="width:auto;min-width:130px">
                    <option v-for="o in options(m.key)" :key="o.value || o" :value="o.value || o">{{ o.label || o }}</option>
                  </select>
                  <input v-else-if="m.key.endsWith('api_key')" type="password" v-model="s.values[m.key]" :placeholder="m.set ? '已配置，留空不修改' : '未配置'" style="width:230px" />
                  <input v-else :type="settingType(m.key)==='number' ? 'number' : 'text'" v-model="s.values[m.key]" :step="settingType(m.key)==='number' ? 'any' : null" style="width:230px" />
                </div>
              </div>
            </div>
          </div>

          <div class="card card-pad">
            <h4 class="section-title">文献库维护</h4>
            <div class="row wrap">
              <button class="btn" @click="reindexAll" :disabled="!isAdmin">重建全部向量索引</button>
            </div>
          </div>
        </div>

        <div class="stack" v-if="isAdmin">
          <div class="card card-pad" v-if="system">
            <h4 class="section-title">系统信息</h4>
            <div class="set-row"><span class="lab">版本</span><span class="small">{{ system.app.name }} v{{ system.app.version }}</span></div>
            <div class="set-row"><span class="lab">运行环境</span><span class="small">Python {{ system.python }} · SQLite {{ system.sqlite }}</span></div>
            <div class="set-row"><span class="lab">文献 / 片段</span><span class="small">{{ system.database.documents }} / {{ system.database.chunks }}</span></div>
            <div class="set-row"><span class="lab">向量</span><span class="small">{{ system.database.chunk_vectors }} 个片段向量</span></div>
            <div class="set-row"><span class="lab">存储</span><span class="small">DB {{ fmtBytes(system.database.db_bytes) }} · 文件 {{ fmtBytes(system.database.files_bytes) }}</span></div>
            <div class="set-row"><span class="lab">认证</span><span class="small">{{ system.auth_enabled ? '已开启' : '未开启（单机模式）' }}</span></div>
            <div class="set-row"><span class="lab">数据目录</span><span class="small" style="font-family:var(--mono);font-size:11px">{{ system.paths.data }}</span></div>
          </div>

          <div class="card card-pad" v-if="state.users.length">
            <h4 class="section-title">用户 <span class="muted">{{ state.users.length }} 个</span></h4>
            <div class="set-row" v-for="u in state.users" :key="u.id">
              <span class="lab">{{ u.display_name || u.username }} <small>{{ u.username }} · {{ u.role }}</small></span>
              <span class="tag">{{ u.role === 'admin' ? '管理员' : '只读' }}</span>
            </div>
          </div>

          <div class="card card-pad">
            <div class="row" style="justify-content:space-between">
              <h4 class="section-title" style="margin:0">审计日志</h4>
              <button class="btn sm" @click="runAudit">刷新</button>
            </div>
            <div class="row" style="margin:8px 0">
              <select v-model="audit.action" @change="runAudit">
                <option value="">全部动作</option>
                <option v-for="a in audit.actions" :key="a" :value="a">{{ a }}</option>
              </select>
            </div>
            <div v-if="audit.loading" class="muted small"><span class="spinner"></span> 加载中…</div>
            <div v-else>
              <div class="set-row" v-for="l in audit.items" :key="l.id" style="align-items:flex-start">
                <span class="lab" style="font-size:12px">
                  <b>{{ l.action }}</b> · {{ l.target }}
                  <small>{{ l.actor }} · {{ fmtDate(l.created_at) }}<template v-if="l.detail"> · {{ l.detail }}</template></small>
                </span>
              </div>
              <div class="muted small" v-if="!audit.items.length">暂无日志，点击刷新。</div>
            </div>
          </div>
        </div>
      </div>

      <div class="card card-pad">
        <h4 class="section-title">关于文枢</h4>
        <div class="muted small" style="line-height:1.8">
          文枢 LitVault 是面向科研文献的本地优先知识库与 RAG 检索增强智能体。默认离线可运行：无 API Key 时使用抽取式摘要与哈希向量演示完整流程；配置 DeepSeek / OpenAI 兼容接口或 Ollama 后自动切换在线模型。
          支持按研究主题整理文献、比较方法并回查原文。
        </div>
      </div>
    </div>`,
  };
  /* @@PART2END@@ */

  /* ---------------- 报告书 ---------------- */
  const reportState = reactive({
    list: [], templates: [], sources: [], draft: null, key: "", job: null,
    loading: false, busy: false, error: "", editingSetup: false, sourceQuery: "",
    form: { title: "", template: "health", brief: "", source_ids: [], basis_ids: [] },
    content: "", instruction: "",
  });
  let reportLoad = 0;

  async function loadReports(id) {
    const s = reportState;
    const version = ++reportLoad;
    s.loading = true;
    s.error = "";
    try {
      const [list, templates, sources, draft] = await Promise.all([
        api.get("/api/reports"), api.get("/api/reports/templates"), api.get("/api/reports/sources"),
        id ? api.get("/api/reports/" + encodeURIComponent(id)) : null,
      ]);
      if (version !== reportLoad) return;
      s.list = list.items;
      s.templates = templates.items;
      s.sources = sources.items;
      s.draft = draft;
      s.editingSetup = false;
      s.sourceQuery = "";
      s.form = draft
        ? {title: draft.title, template: draft.template, brief: draft.brief, source_ids: [...draft.source_ids], basis_ids: [...(draft.basis_ids || [])]}
        : {title: "", template: "health", brief: "", source_ids: [], basis_ids: []};
      selectReportSection(draft?.sections[0]?.key || "");
      s.job = null;
      if (draft?.job_id) pollReportJob(draft.id, draft.job_id, version);
    } catch (e) {
      if (version === reportLoad) s.error = e.message;
    } finally {
      if (version === reportLoad) s.loading = false;
    }
  }

  function selectReportSection(key) {
    const s = reportState;
    const section = s.draft?.sections.find(item => item.key === key);
    s.key = key;
    s.content = section?.content || "";
    s.instruction = section?.instruction || "";
  }

  async function pollReportJob(id, jobId, version = reportLoad) {
    const s = reportState;
    while (version === reportLoad && state.view === "reports") {
      try {
        const job = await api.get("/api/jobs/" + jobId);
        if (version !== reportLoad) return;
        s.job = job;
        if (["done", "failed"].includes(job.status)) {
          const fresh = await api.get("/api/reports/" + id);
          if (version !== reportLoad) return;
          s.draft = fresh;
          selectReportSection(s.key);
          s.error = job.status === "failed" ? job.error : "";
          return;
        }
      } catch (e) {
        if (version === reportLoad) s.error = e.message;
        return;
      }
      await new Promise(resolve => setTimeout(resolve, 850));
    }
  }

  const ReportsView = {
    setup() { return { s: reportState, state, fmtDate, go, openDoc, renderMd }; },
    computed: {
      section() { return this.s.draft?.sections.find(item => item.key === this.s.key); },
      template() { return this.s.templates.find(item => item.id === this.s.form.template); },
      visibleSources() {
        const query = this.s.sourceQuery.trim().toLowerCase();
        return this.s.sources.filter(item => [item.title, item.filename].some(text => (text || "").toLowerCase().includes(query)));
      },
      working() { return this.s.busy || ["queued", "running"].includes(this.s.job?.status); },
      dirty() { return this.section && (this.s.content !== this.section.content || this.s.instruction !== this.section.instruction); },
      completed() { return this.s.draft?.sections.filter(item => item.content.trim()).length || 0; },
      prepared() { return this.s.draft?.sections.filter(item => item.notes?.trim()).length || 0; },
      offline() { return state.meta?.mode === "demo"; },
    },
    methods: {
      async run(action) {
        const version = reportLoad;
        this.s.error = "";
        this.s.busy = true;
        try { await action(); }
        catch (e) { if (version === reportLoad) this.s.error = e.message; }
        finally { this.s.busy = false; }
      },
      open(id) {
        if (this.dirty && !confirm("此章节有未保存的修改，继续打开其他草稿？")) return;
        go(id ? "reports/" + id : "reports");
      },
      changeDraft(event) {
        const id = event.target.value;
        event.target.value = this.s.draft?.id || "";
        this.open(id);
      },
      select(key) {
        if (this.dirty && !confirm("此章节有未保存的修改，继续切换章节？")) return;
        selectReportSection(key);
      },
      create() {
        return this.run(async () => {
          const draft = await api.post("/api/reports", {...this.s.form, basis_ids: this.s.form.basis_ids.filter(id => this.s.form.source_ids.includes(id))});
          this.open(draft.id);
        });
      },
      editSetup() {
        const draft = this.s.draft;
        this.s.form.brief = draft.brief;
        this.s.form.source_ids = [...draft.source_ids];
        this.s.form.basis_ids = [...(draft.basis_ids || [])];
        this.s.editingSetup = !this.s.editingSetup;
      },
      saveSetup() {
        return this.run(async () => {
          this.s.draft = await api.put("/api/reports/" + this.s.draft.id + "/setup", {
            brief: this.s.form.brief, source_ids: this.s.form.source_ids, basis_ids: this.s.form.basis_ids.filter(id => this.s.form.source_ids.includes(id)),
          });
          this.s.editingSetup = false;
        });
      },
      async saveSection() {
        const section = this.section;
        this.s.draft = await api.put("/api/reports/" + this.s.draft.id + "/sections/" + section.key, {
          content: this.s.content, instruction: this.s.instruction, revision: section.revision,
        });
        selectReportSection(section.key);
      },
      save() { return this.run(() => this.saveSection()); },
      generate(section, replace = false) {
        if (replace && !this.template?.notes_only && !confirm("确定重写全文？当前已保存的章节会被逐章替换。")) return;
        return this.run(async () => {
          if (this.dirty) await this.saveSection();
          const id = this.s.draft.id;
          const params = new URLSearchParams({ section, replace: String(replace) });
          const started = await api.post("/api/reports/" + id + "/generate?" + params);
          this.s.job = {status: "queued", stage: "排队中", progress: 0};
          pollReportJob(id, started.job_id);
        });
      },
    },
    template: `
      <div class="stack report-page">
        <div class="card card-pad report-bar">
          <label class="report-select">本地草稿
            <select :value="s.draft?.id || ''" @change="changeDraft" :disabled="s.loading || s.busy">
              <option value="">新建申报书</option>
              <option v-for="item in s.list" :key="item.id" :value="item.id">{{ item.title }} · {{ fmtDate(item.updated_at, true) }}</option>
            </select>
          </label>
          <button v-if="s.draft" class="btn" @click="open('')" :disabled="s.busy">新建</button>
        </div>
        <p v-if="s.error" class="storage-notice problem" role="alert">{{ s.error }}</p>
        <div v-if="s.loading" class="empty"><span class="spinner"></span> 加载申报书…</div>
        <template v-else>
          <div class="card card-pad stack" v-if="!s.draft || s.editingSetup">
            <fieldset v-if="!s.draft" class="report-templates">
              <legend>选择模板</legend>
              <label v-for="item in s.templates" :key="item.id" class="report-template" :class="{selected:s.form.template===item.id}">
                <input type="radio" name="report-template" :value="item.id" v-model="s.form.template" />
                <span><strong>{{ item.name }}</strong><small>{{ item.version }}</small></span>
              </label>
            </fieldset>
            <p v-if="template" class="small muted">{{ template.note }} <a :href="template.url" target="_blank" rel="noopener">查看模板说明</a> <a v-if="template.policy_url" :href="template.policy_url" target="_blank" rel="noopener">查看申报要求</a></p>
            <label class="field" v-if="!s.draft"><span>项目名称</span><input v-model="s.form.title" maxlength="180" placeholder="输入拟申报项目名称" /></label>
            <label class="field"><span>项目信息</span><textarea v-model="s.form.brief" rows="5" maxlength="12000" placeholder="可填写研究问题、目标、技术路线、真实前期成果、团队、预算及地区或专项要求"></textarea></label>
            <div class="stack">
              <label class="field"><span>参考文献 · 已选 {{ s.form.source_ids.length }} 篇</span><input v-model="s.sourceQuery" placeholder="按标题或文件名查找文献" /></label>
              <div class="report-sources">
                <label v-for="item in visibleSources" :key="item.id">
                  <input type="checkbox" :value="item.id" v-model="s.form.source_ids" :disabled="!s.form.source_ids.includes(item.id) && s.form.source_ids.length >= 60" />
                  <span>{{ item.title || item.filename }}</span>
                </label>
                <div v-if="!visibleSources.length" class="small muted">{{ s.sources.length ? '没有匹配的文献' : '请先在文献库上传并完成入库' }}</div>
              </div>
              <details v-if="s.form.source_ids.length"><summary>标记申请方前期成果</summary>
                <div class="report-sources"><label v-for="item in s.sources.filter(x => s.form.source_ids.includes(x.id))" :key="item.id">
                  <input type="checkbox" :value="item.id" v-model="s.form.basis_ids"/><span>{{ item.title || item.filename }}</span>
                </label></div></details>
              <div class="row wrap">
                <button v-if="!s.draft" class="btn primary" :disabled="s.busy || !s.form.title.trim() || !s.form.source_ids.length" @click="create">创建草稿</button>
                <button v-else class="btn primary" :disabled="working || !s.form.source_ids.length" @click="saveSetup">保存项目材料</button>
                <button v-if="s.editingSetup" class="btn" @click="editSetup">取消</button>
              </div>
            </div>
          </div>

          <template v-if="s.draft && !s.editingSetup">
            <div class="card card-pad report-bar">
              <div class="grow"><h2>{{ s.draft.title }}</h2><span class="small muted">{{ template?.name }} · {{ completed }}/{{ s.draft.sections.length }} 章已有正文<template v-if="template?.notes_only"> · 已整理 {{ prepared }} 章材料</template></span></div>
              <button class="btn" :disabled="working" @click="editSetup">项目材料</button>
              <button v-if="template?.notes_only" class="btn primary" :disabled="working" @click="generate('', prepared===s.draft.sections.length)">{{ prepared===s.draft.sections.length ? '刷新全书写作材料' : '整理全书写作材料' }}</button>
              <button v-else-if="completed < s.draft.sections.length" class="btn primary" :disabled="working" @click="generate('')">{{ completed ? '生成剩余章节' : offline ? '生成全书提纲' : '生成整份申报书' }}</button>
              <button v-else-if="!offline" class="btn" :disabled="working" @click="generate('', true)">重写全文</button>
              <a class="btn" v-if="!dirty && !working && completed" :href="'/api/reports/' + s.draft.id + '/export?fmt=docx'">下载 Word</a>
              <a class="btn" v-if="!dirty && !working && completed" :href="'/api/reports/' + s.draft.id + '/export?fmt=md'">下载 Markdown</a>
            </div>
            <p class="small muted" v-if="template?.notes_only">{{ template.note }} <a :href="template.policy_url" target="_blank" rel="noopener">查看申报要求</a></p>
            <p class="small muted" v-else-if="offline">未配置大模型，当前可生成带证据的提纲。配置模型后可生成完整正文和重写章节。</p>
            <div class="card card-pad" v-if="working && s.job" role="status">
              <div class="small">{{ s.job.stage || '生成中' }}</div>
              <div class="progress"><i :style="{width:(s.job.progress || 0) + '%'}"></i></div>
            </div>
            <div class="report-editor">
              <nav class="card card-pad report-chapters" aria-label="申报书章节">
                <button v-for="part in s.draft.sections" :key="part.key" class="btn" :class="{primary: part.key===s.key}" :disabled="working" @click="select(part.key)">
                  <span>{{ part.title }}</span><small v-if="part.content.trim()">已写</small>
                </button>
              </nav>
              <section class="card card-pad stack" v-if="section">
                <div><h3>{{ section.title }}</h3><div class="small muted">{{ template?.sections.find(item => item.key === section.key)?.guidance }}</div></div>
                <label class="field"><span>章节正文</span><textarea v-model="s.content" rows="16" maxlength="60000" :disabled="working" :placeholder="template?.notes_only ? '核对下方文献依据后，在此撰写正文' : '可手动撰写，或由模型生成后编辑'"></textarea></label>
                <label class="field"><span>{{ template?.notes_only ? '本章检索与核对要求' : '本章修改要求' }}</span><textarea v-model="s.instruction" rows="2" maxlength="3000" :disabled="working" placeholder="可指定本章重点、检索关键词或需核对的论点"></textarea></label>
                <div class="row wrap">
                  <button class="btn primary" :disabled="working || !dirty" @click="save">保存章节</button>
                  <button class="btn" :disabled="working || (!template?.notes_only && offline && !!s.content.trim())" @click="generate(section.key)">{{ template?.notes_only ? '整理本章材料' : s.content.trim() ? '按要求重生成本章' : offline ? '生成本章提纲' : '生成本章' }}</button>
                  <span v-if="dirty" class="small muted">有未保存的修改</span>
                </div>
                <details v-if="s.content"><summary>正文预览</summary><div class="md" v-html="renderMd(s.content)"></div></details>
                <details v-if="section.notes" open><summary>本章写作材料</summary><div class="md" v-html="renderMd(section.notes)"></div></details>
                <div v-if="section.sources.length">
                  <h4 class="section-title">本章文献依据</h4>
                  <details v-for="source in section.sources" :key="source.ref" class="report-reference">
                    <summary>[R{{ source.ref }}] {{ source.title }}<template v-if="source.page"> · 第 {{ source.page }} 页</template></summary>
                    <p class="small">{{ source.excerpt }}</p>
                    <button class="btn sm" @click="openDoc(source.doc_id, source.page)">打开原文</button>
                  </details>
                </div>
              </section>
            </div>
          </template>
        </template>
      </div>`,
  };

  /* ---------------- 根组件 ---------------- */
  const App = {
    components: { DashboardView, LibraryView, DocDetailView, SearchView, ChatView, ReportsView, SettingsView },
    setup() {
      const booted = computed(() => state.booted);
      const navItems = [
        { key: "dashboard", label: "概览", ico: "◈" },
        { key: "library", label: "文献库", ico: "▤", count: () => state.libraryTotal },
        { key: "search", label: "智能检索", ico: "⌕" },
        { key: "chat", label: "知识问答", ico: "✦" },
        { key: "reports", label: "报告书生成", ico: "▧", visible: canManageLibrary },
        { key: "settings", label: "设置", ico: "⚙" },
      ];
      const titles = { dashboard: "概览", library: "文献库", doc: "文献详情", search: "智能检索", chat: "知识问答", reports: "报告书生成", settings: "设置" };
      const subtitle = computed(() => {
        if (state.view === "dashboard") return "文献知识库 · RAG 检索增强 · 本地优先";
        if (state.view === "library") return "管理你的文献资产";
        if (state.view === "doc") return state.doc ? (state.doc.collection || "文献详情") : "加载中";
        if (state.view === "search") return "混合检索 + 智能联想";
        if (state.view === "chat") return state.chat.meta && state.chat.meta.demo ? "演示模式（未配置大模型）" : "强制溯源 · 无资料拒答";
        if (state.view === "reports") return "从本地文献撰写科研项目申报书";
        return "模型、向量与安全策略";
      });
      function nav(item) { go(item.key); }
      function onCite(e) { handleCiteClick(e); }
      return {
        state, nav, navItems: computed(() => navItems.filter(item => !item.visible || item.visible())), titles, subtitle, booted,
        onCite, docTab, goPage, docFile, exportDoc, askFromDoc, boot,
        handleFiles, pickFiles, dropOver, dropLeave, dropFiles,
        setDocFilter, resetDocFilters, saveDocMeta, toggleFavorite, docAction,
        runSearch, expandQuery, openDoc, sendChat, stopChat, askQuestion, useEvidence, copyText,
        deleteConversation, startNewChat, loadChunks, switchDocTab, loadSuggestions,
        loadSettings, saveSettings, testLLM, testEmbedding, reindexAll, loadAudit,
        doLogin, doLogout, fmtDate, fmtBytes, pct, authorsText, arr, go, esc, renderMd,
        safeParse,
      };
    },
    template: `
    <div class="shell" v-if="state.booted">
      <aside class="sidebar">
        <div class="brand">
          <img src="/favicon.svg" alt="logo" />
          <div class="brand-text">
            <div class="brand-name">文枢</div>
            <div class="brand-sub">LitVault</div>
          </div>
        </div>
        <nav class="nav">
          <button class="nav-item" v-for="it in navItems" :key="it.key" :class="{active: state.view === it.key || (it.key==='library' && state.view==='doc')}" @click="nav(it)">
            <span class="ico">{{ it.ico }}</span>
            <span class="label">{{ it.label }}</span>
            <span class="badge-count" v-if="it.count && it.count() != null">{{ it.count() }}</span>
          </button>
        </nav>
        <div class="sidebar-foot">
          <div class="mode-chip" :class="state.meta?.mode === 'live' ? 'live' : ''" :title="state.meta?.llm?.label">
            <span class="dot"></span>
            <span>{{ state.meta?.llm?.label || '模型信息加载中' }}</span>
          </div>
          <div class="tiny">文献原件保存在本地<br/>答案标注原文出处</div>
          <div class="tiny" v-if="state.auth.user" style="display:flex;justify-content:space-between;align-items:center">
            <span>{{ state.auth.user.username }}</span>
            <button class="icon-btn" style="color:#8b96b3" @click="doLogout" title="退出登录">⏻</button>
          </div>
        </div>
      </aside>

      <main class="main">
        <header class="topbar">
          <div>
            <h1>{{ titles[state.view] || '文枢' }}</h1>
            <div class="crumb">{{ subtitle }}</div>
          </div>
          <div class="spacer"></div>
          <button class="btn ghost sm" @click="go('library')">文献库</button>
          <button class="btn primary sm" @click="go('chat')">问一问</button>
        </header>
        <div class="content">
          <DashboardView v-if="state.view === 'dashboard'" />
          <LibraryView v-else-if="state.view === 'library'" />
          <DocDetailView v-else-if="state.view === 'doc'" />
          <SearchView v-else-if="state.view === 'search'" />
          <ChatView v-else-if="state.view === 'chat'" />
          <ReportsView v-else-if="state.view === 'reports'" />
          <SettingsView v-else-if="state.view === 'settings'" />
        </div>
      </main>
      <div class="toasts">
        <div class="toast" :class="t.kind" v-for="t in state.toasts" :key="t.id">{{ t.msg }}</div>
      </div>
    </div>
    <div v-else class="shell" style="align-items:center;justify-content:center">
      <div class="empty" v-if="!state.bootError"><span class="spinner"></span> 正在启动文枢…</div>
      <div class="empty" v-else role="alert">
        <div>{{ state.bootError }}</div>
        <button class="btn primary" style="margin-top:12px" @click="boot">重试连接</button>
      </div>
    </div>
    <div class="modal-mask" v-if="state.booted && state.meta && state.meta.auth_enabled && !state.auth.user">
      <div class="modal" style="max-width:380px">
        <h3>登录文枢</h3>
        <div class="muted small" style="margin-bottom:14px">该知识库已开启访问控制。</div>
        <label class="field"><span>用户名</span><input v-model="state.auth.username" autocomplete="username" @keyup.enter="doLogin" /></label>
        <label class="field"><span>密码</span><input v-model="state.auth.password" type="password" autocomplete="current-password" @keyup.enter="doLogin" /></label>
        <div class="tag err" v-if="state.auth.error" style="margin-bottom:10px">{{ state.auth.error }}</div>
        <button class="btn primary" style="width:100%" @click="doLogin" :disabled="state.auth.busy">
          <span v-if="state.auth.busy" class="spinner"></span> 登录
        </button>
        <div class="tiny muted" style="margin-top:12px">首次启动时，初始管理员账号见 data/initial_admin.txt（或设置环境变量 ADMIN_PASSWORD）。</div>
      </div>
    </div>`,
  };

  createApp(App).mount("#app");
  boot();
})();
