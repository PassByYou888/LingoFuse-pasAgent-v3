/* pasAgent Hub Web console: dependency-free vanilla JS. */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const state = {
    token: sessionStorage.getItem("pasagent_hub_token") || "",
    principal: null,
    view: "dashboard",
    health: null,
    manifest: null,
    tools: [],
    subagents: {},
    workflows: {},
    tasks: [],
    selectedTaskId: null,
    taskFilter: "",
    triggers: [],
    checkpoints: [],
    sessions: [],
    currentSessionId: null,
    rawTab: "health",
  };

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, value] of Object.entries(attrs)) {
        if (value === undefined || value === null) continue;
        if (key === "className") node.className = value;
        else if (key === "dataset") Object.assign(node.dataset, value);
        else if (key === "onClick") node.addEventListener("click", value);
        else if (key === "text") node.textContent = value;
        else if (key === "title") node.title = value;
        else if (key === "disabled") node.disabled = Boolean(value);
        else if (key === "value") node.value = value;
        else node.setAttribute(key, String(value));
      }
    }
    for (const child of children.flat()) {
      if (child === undefined || child === null) continue;
      if (child instanceof Node) node.appendChild(child);
      else node.appendChild(document.createTextNode(String(child)));
    }
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
    return node;
  }

  function toast(message, isError) {
    const box = $("toast");
    box.textContent = message;
    box.className = "toast" + (isError ? " error" : "");
    box.hidden = false;
    window.clearTimeout(toast._timer);
    toast._timer = window.setTimeout(() => { box.hidden = true; }, 3600);
  }

  async function request(path, options, tokenOverride) {
    const opts = Object.assign({ method: "GET", headers: {} }, options || {});
    const token = tokenOverride !== undefined ? tokenOverride : state.token;
    const headers = Object.assign({ Accept: "application/json" }, opts.headers);
    if (token) headers.Authorization = "Bearer " + token;
    if (opts.body !== undefined && opts.body !== null) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const response = await fetch(path, { method: opts.method, headers, body: opts.body });
    let data = null;
    try { data = await response.json(); } catch (err) { data = null; }
    if (!response.ok) {
      const message = (data && data.error) ? data.error : ("HTTP " + response.status);
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function badge(text, kind) {
    return el("span", { className: "badge " + (kind || ""), text: text });
  }

  function statusKind(status) {
    if (status === "succeeded" || status === "up" || status === "ok") return "ok";
    if (status === "failed" || status === "down" || status === "error") return "bad";
    if (status === "running" || status === "pending") return "info";
    if (status === "cancelled" || status === "disabled") return "warn";
    return "";
  }

  function showLogin(message) {
    $("app-shell").hidden = true;
    $("login-view").hidden = false;
    $("login-error").textContent = message || "";
    $("token-input").focus();
  }

  function showApp() {
    $("login-view").hidden = true;
    $("app-shell").hidden = false;
  }

  function renderUserChip() {
    const chip = clear($("user-chip"));
    if (!state.principal) return;
    chip.appendChild(el("strong", { text: state.principal.user || "anonymous" }));
    chip.appendChild(el("div", { text: "角色：" + state.principal.role }));
    chip.appendChild(el("div", { text: "租户：" + state.principal.tenant }));
    if (state.principal.anonymous) chip.appendChild(el("div", { className: "muted", text: "免鉴权本机模式" }));
  }

  function setConnection(ok, text) {
    const pill = $("connection-status");
    pill.textContent = text;
    pill.className = "status-pill " + (ok ? "ok" : "bad");
  }

  async function connect(token, silent) {
    const clean = (token || "").trim();
    try {
      const principal = await request("/api/whoami", { method: "GET" }, clean);
      state.token = clean;
      state.principal = principal;
      if (clean) sessionStorage.setItem("pasagent_hub_token", clean);
      else sessionStorage.removeItem("pasagent_hub_token");
      showApp();
      renderUserChip();
      setConnection(true, principal.anonymous ? "本机免鉴权" : "已连接");
      await loadAll();
      return true;
    } catch (err) {
      if (!silent) $("login-error").textContent = err.message || "连接失败";
      return false;
    }
  }

  function logout(message) {
    state.token = "";
    state.principal = null;
    sessionStorage.removeItem("pasagent_hub_token");
    setConnection(false, "未连接");
    showLogin(message || "");
  }

  async function loadAll() {
    try {
      const [health, manifest, tools, subagents, workflows, tasks, triggers, checkpoints, sessions] = await Promise.all([
        request("/api/health"),
        request("/api/manifest"),
        request("/api/tools"),
        request("/api/subagents"),
        request("/api/workflows"),
        request("/api/tasks?limit=100"),
        request("/api/triggers"),
        request("/api/checkpoints"),
        request("/api/sessions?limit=100"),
      ]);
      state.health = health;
      state.manifest = manifest;
      state.tools = (tools && tools.tools) || [];
      state.subagents = (subagents && subagents.subagents) || {};
      state.workflows = (workflows && workflows.workflows) || {};
      state.tasks = (tasks && tasks.tasks) || [];
      state.triggers = (triggers && triggers.triggers) || [];
      state.checkpoints = (checkpoints && checkpoints.checkpoints) || [];
      state.sessions = (sessions && sessions.sessions) || [];
      if (!state.currentSessionId || !state.sessions.some((s) => s.id === state.currentSessionId)) {
        state.currentSessionId = state.sessions.length ? state.sessions[0].id : null;
      }
      renderAgents();
      renderSessionSelect();
      renderCurrentView();
      setConnection(health && health.ok, health && health.ok ? "健康" : "存在告警");
    } catch (err) {
      if (err.status === 401) logout("登录已失效，请重新输入访问令牌。");
      else {
        setConnection(false, "连接异常");
        toast(err.message || "加载失败", true);
      }
    }
  }

  async function refreshTasks(silent) {
    try {
      const filter = state.taskFilter ? ("&status=" + encodeURIComponent(state.taskFilter)) : "";
      const data = await request("/api/tasks?limit=100" + filter);
      state.tasks = (data && data.tasks) || [];
      if (state.view === "tasks") renderTaskList();
      if (state.view === "dashboard") renderDashboard();
      if (state.selectedTaskId) await loadTaskDetail(state.selectedTaskId, true);
    } catch (err) {
      if (!silent) toast(err.message || "刷新任务失败", true);
    }
  }

  function renderAgents() {
    const selectChat = $("chat-agent");
    const selectTask = $("task-agent");
    const chatValue = selectChat.value || "default";
    const taskValue = selectTask.value || "default";
    for (const select of [selectChat, selectTask]) {
      clear(select);
      select.appendChild(el("option", { value: "default", text: "default · Hub 默认智能体" }));
      for (const [name, spec] of Object.entries(state.subagents || {})) {
        if (name === "default") continue;
        const desc = spec.description ? (" · " + spec.description) : "";
        select.appendChild(el("option", { value: name, text: name + desc }));
      }
    }
    selectChat.value = Array.from(selectChat.options).some((o) => o.value === chatValue) ? chatValue : "default";
    selectTask.value = Array.from(selectTask.options).some((o) => o.value === taskValue) ? taskValue : "default";
  }

  function statCard(label, value, sub) {
    return el("div", { className: "stat-card" },
      el("div", { className: "stat-label", text: label }),
      el("div", { className: "stat-value", text: String(value) }),
      el("div", { className: "stat-sub", text: sub || "" })
    );
  }

  function kv(key, value) {
    return el("div", { className: "kv" },
      el("div", { className: "k", text: key }),
      el("div", { className: "v", text: value === undefined || value === null || value === "" ? "—" : String(value) })
    );
  }

  function renderDashboard() {
    const health = state.health || {};
    const manifest = state.manifest || {};
    const orchestration = health.orchestration || {};
    const taskCounts = orchestration.tasks || {};
    const connectors = health.connectors || [];
    const upCount = connectors.filter((c) => c.status === "up").length;
    const stats = clear($("stat-grid"));
    stats.appendChild(statCard("Hub 版本", manifest.hub_version || "—", "manifest schema v" + (manifest.schema_version || "?")));
    stats.appendChild(statCard("工具数", health.tools ?? state.tools.length, "已注册 ToolSpec"));
    stats.appendChild(statCard("连接器在线", upCount + " / " + connectors.length, "内置 / LingoFuse / MCP"));
    stats.appendChild(statCard("任务", taskCounts.running || 0, "运行中；总计 " + (orchestration.total_tasks || 0)));
    stats.appendChild(statCard("工作流", (orchestration.workflows || []).length, "DAG 已配置"));
    stats.appendChild(statCard("子智能体", Math.max(0, (orchestration.subagents || []).length - 1), "不含 default"));
    stats.appendChild(statCard("触发器", (state.triggers || []).length, "interval / once / event"));
    stats.appendChild(statCard("检查点", (health.checkpoints && health.checkpoints.count) || 0, health.checkpoints && health.checkpoints.enabled ? "已启用" : "未启用"));

    const connBox = clear($("connector-list"));
    if (!connectors.length) connBox.appendChild(el("p", { className: "muted", text: "暂无连接器。" }));
    for (const connector of connectors) {
      connBox.appendChild(el("div", { className: "item-row" },
        el("div", { className: "item-main" },
          el("div", { className: "item-title" }, connector.id + " ", badge(connector.status, statusKind(connector.status))),
          el("div", { className: "item-sub", text: connector.kind + " · language=" + (connector.language || "agnostic") + (connector.error ? (" · " + connector.error) : "") })
        )
      ));
    }

    const recent = clear($("recent-tasks"));
    const recentTasks = (state.tasks || []).slice(0, 6);
    if (!recentTasks.length) recent.appendChild(el("p", { className: "muted", text: "还没有任务记录。" }));
    for (const task of recentTasks) {
      recent.appendChild(el("div", { className: "item-row" },
        el("div", { className: "item-main" },
          el("div", { className: "item-title", text: task.name || task.id }),
          el("div", { className: "item-sub", text: task.kind + " · " + (task.agent || "workflow") + " · " + task.created_at })
        ),
        badge(task.status, statusKind(task.status))
      ));
    }

    const summary = clear($("manifest-summary"));
    summary.appendChild(kv("工作区", manifest.workspace));
    summary.appendChild(kv("语言", (manifest.languages || []).join(", ") || "—"));
    summary.appendChild(kv("模型", ((manifest.model || {}).provider || "—") + " / " + ((manifest.model || {}).model || "—")));
    summary.appendChild(kv("权限模式", (manifest.permission || {}).mode));
    summary.appendChild(kv("编排", manifest.orchestration && manifest.orchestration.enabled ? "启用" : "禁用"));
    summary.appendChild(kv("部署租户", ((manifest.deployment || {}).tenants || []).join(", ") || "default"));
  }

  function messageText(content) {
    if (typeof content === "string") return content;
    if (Array.isArray(content)) {
      return content
        .filter((item) => item && item.type === "text")
        .map((item) => item.text || "")
        .join("\n");
    }
    return content === undefined || content === null ? "" : String(content);
  }

  function renderSessionSelect() {
    const select = $("chat-session");
    clear(select);
    if (!state.sessions.length) {
      select.appendChild(el("option", { value: "", text: "暂无会话，发送消息时自动创建" }));
      select.disabled = true;
    } else {
      select.disabled = false;
      for (const session of state.sessions) {
        const title = session.title || session.id;
        select.appendChild(el("option", {
          value: session.id,
          text: title + " · " + (session.turn_count || 0) + " 轮",
        }));
      }
      if (state.currentSessionId) select.value = state.currentSessionId;
    }
  }

  async function loadChatHistory() {
    const log = clear($("chat-log"));
    if (!state.currentSessionId) {
      log.appendChild(el("div", { className: "chat-empty", text: "开始新的多轮会话。会话历史会持久化到工作区 .pasagent/sessions。" }));
      return;
    }
    const data = await request("/api/sessions/" + encodeURIComponent(state.currentSessionId));
    const session = (data && data.session) || {};
    const messages = session.messages || [];
    let rendered = 0;
    for (const message of messages) {
      if (!message || (message.role !== "user" && message.role !== "assistant")) continue;
      const text = messageText(message.content).trim();
      if (!text) continue;
      if (message.role === "user") addChat("user", text, "你 · " + (session.agent || "default"));
      else addChat("assistant", text, "assistant · 历史记录");
      rendered += 1;
    }
    if (!rendered) {
      log.appendChild(el("div", { className: "chat-empty", text: "这个会话还没有消息，输入内容开始对话。" }));
    }
  }

  async function refreshSessions(preferredId) {
    const data = await request("/api/sessions?limit=100");
    state.sessions = (data && data.sessions) || [];
    if (preferredId) state.currentSessionId = preferredId;
    if (!state.currentSessionId || !state.sessions.some((s) => s.id === state.currentSessionId)) {
      state.currentSessionId = state.sessions.length ? state.sessions[0].id : null;
    }
    renderSessionSelect();
    await loadChatHistory();
  }

  async function createSession() {
    try {
      const data = await request("/api/sessions", {
        method: "POST",
        body: { agent: $("chat-agent").value || "default" },
      });
      const session = data && data.session;
      await refreshSessions(session && session.id);
      $("chat-input").focus();
      return session;
    } catch (err) {
      toast(err.message || "新建会话失败", true);
      return null;
    }
  }

  function addChat(role, text, meta) {
    const log = $("chat-log");
    const empty = log.querySelector(".chat-empty");
    if (empty) empty.remove();
    const box = el("div", { className: "chat-msg " + role });
    if (meta) box.appendChild(el("div", { className: "chat-meta", text: meta }));
    box.appendChild(el("div", { text: text }));
    log.appendChild(box);
    log.scrollTop = log.scrollHeight;
    return box;
  }

  async function streamTaskEvents(taskId, onEvent) {
    const headers = { Accept: "text/event-stream" };
    if (state.token) headers.Authorization = "Bearer " + state.token;
    const response = await fetch("/api/tasks/" + encodeURIComponent(taskId) + "/events", {
      method: "GET",
      headers,
    });
    if (!response.ok) {
      let data = null;
      try { data = await response.json(); } catch (err) { data = null; }
      throw new Error((data && data.error) ? data.error : ("HTTP " + response.status));
    }
    if (!response.body) throw new Error("当前浏览器不支持流式响应");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let completed = false;

    function consume(block) {
      let eventName = "message";
      let frameId = null;
      const dataLines = [];
      for (const rawLine of block.split(/\r?\n/)) {
        if (!rawLine || rawLine.startsWith(":")) continue;
        const colon = rawLine.indexOf(":");
        const field = colon >= 0 ? rawLine.slice(0, colon) : rawLine;
        let value = colon >= 0 ? rawLine.slice(colon + 1) : "";
        if (value.startsWith(" ")) value = value.slice(1);
        if (field === "event") eventName = value;
        else if (field === "data") dataLines.push(value);
        else if (field === "id") frameId = value;
      }
      if (!dataLines.length) return;
      let payload = null;
      try { payload = JSON.parse(dataLines.join("\n")); }
      catch (err) { return; }
      if (eventName === "stream_end") completed = true;
      onEvent(eventName, payload, frameId);
    }

    while (true) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      let boundary = buffer.indexOf("\n\n");
      while (boundary >= 0) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        consume(block);
        boundary = buffer.indexOf("\n\n");
      }
    }
    if (buffer.trim()) consume(buffer);
    return completed;
  }

  async function waitForTask(taskId) {
    for (let i = 0; i < 180; i += 1) {
      const task = await request("/api/tasks/" + encodeURIComponent(taskId));
      if (["succeeded", "failed", "cancelled"].includes(task.status)) return task;
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
    }
    throw new Error("等待任务超时");
  }

  async function sendChat(event) {
    event.preventDefault();
    const input = $("chat-input");
    const message = input.value.trim();
    if (!message) return;
    const agent = $("chat-agent").value || "default";
    const wait = $("chat-wait").checked;
    const button = event.submitter || $("chat-form").querySelector("button[type=submit]");
    if (button) button.disabled = true;
    try {
      if (!state.currentSessionId) {
        const created = await request("/api/sessions", { method: "POST", body: { agent } });
        state.currentSessionId = created.session.id;
        await refreshSessions(state.currentSessionId);
      }
      const sessionId = state.currentSessionId;
      input.value = "";
      addChat("user", message, "你 · " + agent);
      const placeholder = addChat("assistant", wait ? "正在连接模型…" : "任务已提交后台运行", agent + " · 实时输出");
      const metaNode = placeholder.querySelector(".chat-meta");
      const bodyNode = placeholder.lastChild;
      let streamed = "";
      let hadContent = false;
      try {
        const data = await request("/api/sessions/" + encodeURIComponent(sessionId) + "/messages", {
          method: "POST",
          body: { message, agent, wait: false },
        });
        let task = data.task;
        if (wait && !["succeeded", "failed", "cancelled"].includes(task.status)) {
          await streamTaskEvents(data.task_id, (eventName, payload) => {
            if (eventName === "content") {
              streamed += String(payload.text || "");
              hadContent = true;
              bodyNode.textContent = streamed;
              const log = $("chat-log");
              log.scrollTop = log.scrollHeight;
            } else if (eventName === "reasoning") {
              if (metaNode) metaNode.textContent = agent + " · 思考中…";
            } else if (eventName === "stage") {
              if (metaNode) metaNode.textContent = agent + " · 第 " + (payload.step || 1) + " 步";
            } else if (eventName === "tool_call") {
              if (metaNode) metaNode.textContent = agent + " · 调用工具 " + (payload.name || "");
            } else if (eventName === "tool_result") {
              if (metaNode) metaNode.textContent = agent + " · 工具 " + (payload.name || "") + (payload.ok ? " 完成" : " 失败");
            } else if (eventName === "task_finished" && payload.answer) {
              if (payload.answer.length > streamed.length) {
                streamed = String(payload.answer);
                hadContent = true;
                bodyNode.textContent = streamed;
              }
            }
          });
          task = await request("/api/tasks/" + encodeURIComponent(data.task_id));
        } else if (!["succeeded", "failed", "cancelled"].includes(task.status)) {
          bodyNode.textContent = "任务已在后台运行：" + data.task_id;
          toast("任务已在后台运行：" + data.task_id);
        }
        if (task.status === "succeeded") {
          const answer = task.result && task.result.answer;
          if (answer && (!hadContent || answer.length > streamed.length)) bodyNode.textContent = answer;
          if (!bodyNode.textContent) bodyNode.textContent = "（无回答内容）";
          await refreshSessions(sessionId);
        } else if (task.status === "cancelled") {
          placeholder.remove();
          addChat("error", "任务已取消：" + (task.error || "任务已取消"), task.id);
        } else if (task.status === "failed") {
          placeholder.remove();
          addChat("error", "任务失败：" + (task.error || "未知错误"), task.id);
        }
        refreshTasks(true);
      } catch (err) {
        placeholder.remove();
        addChat("error", "请求失败：" + (err.message || "未知错误"), agent);
      }
    } catch (err) {
      toast(err.message || "创建会话失败", true);
    } finally {
      if (button) button.disabled = false;
      input.focus();
    }
  }

  function taskRow(task) {
    const selected = task.id === state.selectedTaskId;
    const meta = el("div", { className: "task-meta" },
      badge(task.status, statusKind(task.status)),
      el("span", { className: "muted small", text: task.kind + " · " + (task.agent || "workflow") }),
      el("span", { className: "muted small", text: "尝试 " + (task.attempts || 0) })
    );
    const actions = el("div", { className: "item-actions" });
    if (["pending", "running"].includes(task.status)) {
      actions.appendChild(el("button", {
        className: "danger small-btn", text: "取消",
        onClick: async (ev) => {
          ev.stopPropagation();
          try { await request("/api/tasks/" + encodeURIComponent(task.id) + "/cancel", { method: "POST", body: {} }); toast("已请求取消"); await refreshTasks(true); }
          catch (err) { toast(err.message, true); }
        },
      }));
    }
    if (["failed", "cancelled"].includes(task.status)) {
      actions.appendChild(el("button", {
        className: "secondary small-btn", text: "恢复",
        onClick: async (ev) => {
          ev.stopPropagation();
          try { await request("/api/tasks/" + encodeURIComponent(task.id) + "/resume", { method: "POST", body: {} }); toast("已恢复任务"); await refreshTasks(true); }
          catch (err) { toast(err.message, true); }
        },
      }));
    }
    return el("div", {
      className: "task-row" + (selected ? " selected" : ""),
      onClick: () => { state.selectedTaskId = task.id; renderTaskList(); loadTaskDetail(task.id); },
    },
      el("div", { className: "item-main" },
        el("div", { className: "item-title", text: task.name || task.id }),
        el("div", { className: "item-sub", text: task.id + " · " + (task.created_at || "") }),
        meta
      ),
      actions
    );
  }

  function renderTaskList() {
    const box = clear($("task-list"));
    if (!state.tasks.length) {
      box.appendChild(el("p", { className: "muted", text: "暂无任务。" }));
      return;
    }
    for (const task of state.tasks) box.appendChild(taskRow(task));
  }

  async function loadTaskDetail(taskId, silent) {
    try {
      const task = await request("/api/tasks/" + encodeURIComponent(taskId));
      if (state.selectedTaskId !== taskId) return;
      const box = clear($("task-detail"));
      const actions = el("div", { className: "item-actions" });
      if (["pending", "running"].includes(task.status)) {
        actions.appendChild(el("button", {
          className: "danger small-btn", text: "取消任务",
          onClick: async () => {
            try { await request("/api/tasks/" + encodeURIComponent(task.id) + "/cancel", { method: "POST", body: {} }); toast("已请求取消"); await refreshTasks(true); }
            catch (err) { toast(err.message, true); }
          },
        }));
      }
      if (["failed", "cancelled"].includes(task.status)) {
        actions.appendChild(el("button", {
          className: "secondary small-btn", text: "恢复任务",
          onClick: async () => {
            try { await request("/api/tasks/" + encodeURIComponent(task.id) + "/resume", { method: "POST", body: {} }); toast("已恢复任务"); await refreshTasks(true); }
            catch (err) { toast(err.message, true); }
          },
        }));
      }
      box.appendChild(el("div", { className: "item-row" },
        el("div", { className: "item-main" },
          el("div", { className: "item-title", text: task.name || task.id }),
          el("div", { className: "item-sub", text: task.id })
        ),
        badge(task.status, statusKind(task.status))
      ));
      const grid = el("div", { className: "kv-grid" });
      grid.appendChild(kv("类型", task.kind));
      grid.appendChild(kv("智能体 / 工作流", task.agent || (task.metadata && task.metadata.workflow) || "—"));
      grid.appendChild(kv("尝试次数", task.attempts));
      grid.appendChild(kv("父任务", task.parent_id));
      grid.appendChild(kv("创建时间", task.created_at));
      grid.appendChild(kv("开始时间", task.started_at));
      grid.appendChild(kv("结束时间", task.finished_at));
      grid.appendChild(kv("错误", task.error));
      box.appendChild(grid);
      if (actions.childNodes.length) box.appendChild(actions);
      if (task.result && task.result.answer) {
        box.appendChild(el("h4", { text: "回答" }));
        box.appendChild(el("pre", { className: "json-box", text: task.result.answer }));
      }
      box.appendChild(el("h4", { text: "原始结果" }));
      box.appendChild(el("pre", { className: "json-box", text: JSON.stringify(task.result, null, 2) }));
      if (task.metadata && task.metadata.nodes) {
        box.appendChild(el("h4", { text: "工作流节点状态" }));
        box.appendChild(el("pre", { className: "json-box", text: JSON.stringify(task.metadata.nodes, null, 2) }));
      }
    } catch (err) {
      if (!silent) toast(err.message || "读取任务详情失败", true);
    }
  }

  function renderWorkflows() {
    const box = clear($("workflow-list"));
    const entries = Object.entries(state.workflows || {});
    if (!entries.length) {
      box.appendChild(el("article", { className: "panel" }, el("p", { className: "muted", text: "尚未配置工作流。" })));
      return;
    }
    for (const [name, wf] of entries) {
      const input = el("textarea", { rows: "2", placeholder: "工作流 input，例如：分析当前项目结构" });
      const vars = el("textarea", { rows: "2", placeholder: '可选 variables JSON，例如 {"topic":"demo"}' });
      const nodeList = el("div", { className: "node-list" });
      for (const node of (wf.nodes || [])) {
        const dep = (node.depends_on && node.depends_on.length) ? (" ← " + node.depends_on.join(", ")) : "";
        const detail = node.type === "tool" ? ("tool=" + node.tool) : ("agent=" + (node.agent || "default"));
        nodeList.appendChild(el("div", {
          className: "node-row",
          text: node.id + " [" + node.type + "] " + detail + dep + (node.type === "agent" ? (" · " + (node.prompt || "").slice(0, 90)) : ""),
        }));
      }
      const runBtn = el("button", { className: "primary", text: "运行工作流" });
      runBtn.addEventListener("click", async () => {
        let variables = {};
        if (vars.value.trim()) {
          try { variables = JSON.parse(vars.value); }
          catch (err) { toast("variables 不是合法 JSON", true); return; }
          if (typeof variables !== "object" || Array.isArray(variables)) { toast("variables 必须是 JSON 对象", true); return; }
        }
        runBtn.disabled = true;
        try {
          const data = await request("/api/workflows/" + encodeURIComponent(name) + "/run", {
            method: "POST",
            body: { input: input.value, variables, wait: false },
          });
          toast("已提交工作流任务：" + data.task_id);
          await refreshTasks(true);
        } catch (err) { toast(err.message, true); }
        finally { runBtn.disabled = false; }
      });
      box.appendChild(el("article", { className: "panel workflow-card" },
        el("div", { className: "workflow-actions" },
          el("div", {},
            el("h3", { text: name }),
            el("div", { className: "muted small", text: wf.description || "未填写描述" })
          ),
          badge((wf.nodes || []).length + " 节点", "info")
        ),
        nodeList,
        el("div", { className: "field" }, el("label", { text: "输入" }), input),
        el("div", { className: "field" }, el("label", { text: "变量 JSON（可选）" }), vars),
        el("div", { className: "workflow-actions" }, runBtn)
      ));
    }
  }

  function renderTriggers() {
    const box = clear($("trigger-list"));
    if (!state.triggers.length) {
      box.appendChild(el("p", { className: "muted", text: "没有配置触发器。" }));
      return;
    }
    for (const trigger of state.triggers) {
      const action = trigger.action || {};
      const actionText = action.workflow ? ("workflow=" + action.workflow) : ("prompt=" + (action.prompt || "").slice(0, 80));
      const stateInfo = trigger.state || {};
      const condition = trigger.type === "interval" ? ("每 " + trigger.every_seconds + " 秒") : (trigger.type === "once" ? ("执行于 " + trigger.run_at) : ("事件 " + trigger.event));
      box.appendChild(el("div", { className: "item-row" },
        el("div", { className: "item-main" },
          el("div", { className: "item-title" },
            trigger.id + " ",
            badge(trigger.enabled ? "已启用" : "已禁用", trigger.enabled ? "ok" : ""),
            " ",
            badge(trigger.type || "trigger", "info")
          ),
          el("div", { className: "item-sub", text: condition + " · " + actionText }),
          el("div", { className: "item-sub", text: "运行 " + (stateInfo.run_count || 0) + " 次 · 上次 " + (stateInfo.last_run || "—") + " · 下次 " + (stateInfo.next_run || "—") + (stateInfo.last_error ? (" · 错误：" + stateInfo.last_error) : "") })
        )
      ));
    }
  }

  function renderSystem() {
    const manifest = state.manifest || {};
    const deployment = manifest.deployment || {};
    const box = clear($("deployment-info"));
    box.appendChild(kv("Hub 版本", manifest.hub_version));
    box.appendChild(kv("监听地址", (deployment.host || "—") + ":" + (deployment.port || "—")));
    box.appendChild(kv("鉴权", deployment.auth_enabled ? "已启用" : "已关闭"));
    box.appendChild(kv("令牌数量", deployment.token_count));
    box.appendChild(kv("角色", (deployment.roles || []).join(", ")));
    box.appendChild(kv("租户", (deployment.tenants || []).join(", ") || (state.principal && state.principal.tenant)));
    box.appendChild(kv("当前用户", state.principal ? (state.principal.user + " / " + state.principal.role + " / " + state.principal.tenant) : "—"));
    box.appendChild(kv("工作区", manifest.workspace));

    const cpBox = clear($("checkpoint-list"));
    if (!state.checkpoints.length) cpBox.appendChild(el("p", { className: "muted", text: "暂无检查点。" }));
    for (const cp of state.checkpoints) {
      const actions = el("div", { className: "item-actions" });
      if (state.principal && state.principal.role === "admin") {
        actions.appendChild(el("button", {
          className: "danger small-btn", text: "回滚",
          onClick: async () => {
            try {
              const result = await request("/api/checkpoints/rollback", { method: "POST", body: { checkpoint_id: cp.id } });
              toast(result.ok ? "已回滚检查点" : (result.error || "回滚失败"), !result.ok);
              loadAll();
            } catch (err) { toast(err.message, true); }
          },
        }));
      }
      cpBox.appendChild(el("div", { className: "item-row" },
        el("div", { className: "item-main" },
          el("div", { className: "item-title", text: cp.id }),
          el("div", { className: "item-sub", text: (cp.tool || "") + " · " + (cp.relative_path || cp.path || "") + " · " + (cp.created_at || "") })
        ),
        actions
      ));
    }
    renderRawJson();
  }

  function renderRawJson() {
    let data = null;
    if (state.rawTab === "health") data = state.health;
    else if (state.rawTab === "manifest") data = state.manifest;
    else data = state.tools;
    $("raw-json").textContent = JSON.stringify(data, null, 2);
  }

  function renderCurrentView() {
    if (state.view === "dashboard") renderDashboard();
    else if (state.view === "chat") loadChatHistory().catch((err) => toast(err.message || "读取会话失败", true));
    else if (state.view === "tasks") { renderTaskList(); if (state.selectedTaskId) loadTaskDetail(state.selectedTaskId, true); }
    else if (state.view === "workflows") renderWorkflows();
    else if (state.view === "triggers") renderTriggers();
    else if (state.view === "system") renderSystem();
  }

  const VIEW_META = {
    dashboard: ["总览", "连接器、任务与能力清单摘要"],
    chat: ["对话", "持久化多轮会话，保留上下文并可由 Hub 任务编排执行"],
    tasks: ["任务", "后台任务、取消、恢复与工作流节点状态"],
    workflows: ["工作流", "配置好的 DAG 工作流与模板输入"],
    triggers: ["触发器", "interval / once / event 触发器与事件投递"],
    system: ["系统与安全", "部署、鉴权、检查点与原始健康数据"],
  };

  function switchView(view) {
    state.view = view;
    for (const button of document.querySelectorAll("#main-nav .nav-item")) {
      button.classList.toggle("active", button.dataset.view === view);
    }
    for (const section of document.querySelectorAll(".view")) {
      section.hidden = section.id !== ("view-" + view);
    }
    const meta = VIEW_META[view] || [view, ""];
    $("view-title").textContent = meta[0];
    $("view-subtitle").textContent = meta[1];
    renderCurrentView();
    if (view === "chat") {
      refreshSessions(state.currentSessionId).catch((err) => toast(err.message || "读取会话失败", true));
      $("chat-input").focus();
    }
  }

  function initEvents() {
    $("login-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      $("login-error").textContent = "";
      const ok = await connect($("token-input").value);
      if (ok) $("token-input").value = "";
    });
    $("local-connect-btn").addEventListener("click", async () => {
      $("login-error").textContent = "";
      const ok = await connect("", false);
      if (!ok) $("login-error").textContent = "服务端启用了鉴权，请输入访问令牌。";
    });
    $("logout-btn").addEventListener("click", () => logout(""));
    $("main-nav").addEventListener("click", (event) => {
      const button = event.target.closest(".nav-item");
      if (button) switchView(button.dataset.view);
    });
    $("refresh-btn").addEventListener("click", async () => {
      await loadAll();
      toast("已刷新");
    });
    $("chat-form").addEventListener("submit", sendChat);
    $("chat-session").addEventListener("change", async (event) => {
      state.currentSessionId = event.target.value || null;
      try { await loadChatHistory(); }
      catch (err) { toast(err.message || "读取会话失败", true); }
    });
    $("chat-new-btn").addEventListener("click", createSession);
    $("chat-clear-btn").addEventListener("click", async () => {
      if (!state.currentSessionId) { toast("当前没有会话"); return; }
      try {
        await request("/api/sessions/" + encodeURIComponent(state.currentSessionId) + "/clear", { method: "POST", body: {} });
        await refreshSessions(state.currentSessionId);
        toast("已清空当前会话历史");
      } catch (err) { toast(err.message, true); }
    });
    $("chat-delete-btn").addEventListener("click", async () => {
      if (!state.currentSessionId) { toast("当前没有会话"); return; }
      if (!window.confirm("确定删除当前会话及其历史吗？")) return;
      try {
        await request("/api/sessions/" + encodeURIComponent(state.currentSessionId), { method: "DELETE" });
        state.currentSessionId = null;
        await refreshSessions(null);
        toast("已删除会话");
      } catch (err) { toast(err.message, true); }
    });
    $("chat-input").addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        $("chat-form").requestSubmit();
      }
    });
    $("task-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const prompt = $("task-prompt").value.trim();
      if (!prompt) return;
      const button = event.submitter || event.target.querySelector("button[type=submit]");
      button.disabled = true;
      try {
        const data = await request("/api/tasks", {
          method: "POST",
          body: { prompt, agent: $("task-agent").value || "default", name: $("task-name").value.trim(), wait: false },
        });
        $("task-prompt").value = "";
        $("task-name").value = "";
        toast("任务已提交：" + data.task_id);
        state.selectedTaskId = data.task_id;
        await refreshTasks(true);
      } catch (err) { toast(err.message, true); }
      finally { button.disabled = false; }
    });
    $("task-filter").addEventListener("change", async () => {
      state.taskFilter = $("task-filter").value;
      await refreshTasks();
    });
    $("task-detail-refresh").addEventListener("click", () => {
      if (state.selectedTaskId) loadTaskDetail(state.selectedTaskId);
      else toast("请先选择任务");
    });
    $("run-due-btn").addEventListener("click", async () => {
      try {
        const data = await request("/api/triggers/run-due", { method: "POST", body: {} });
        toast("已运行到期触发器，结果 " + ((data.results || []).length) + " 条");
        await loadAll();
      } catch (err) { toast(err.message, true); }
    });
    $("event-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      let payload = {};
      const raw = $("event-payload").value.trim();
      if (raw) {
        try { payload = JSON.parse(raw); }
        catch (err) { toast("事件负载不是合法 JSON", true); return; }
      }
      try {
        const data = await request("/api/events", {
          method: "POST",
          body: { event: $("event-name").value.trim(), payload },
        });
        toast("事件已发送，命中触发器结果 " + ((data.results || []).length) + " 条");
        $("event-payload").value = "";
        await loadAll();
      } catch (err) { toast(err.message, true); }
    });
    $("reload-btn").addEventListener("click", async () => {
      try {
        await request("/api/reload", { method: "POST", body: {} });
        toast("配置已重载");
        await loadAll();
      } catch (err) { toast(err.message, true); }
    });
    for (const tab of document.querySelectorAll(".tab-btn")) {
      tab.addEventListener("click", () => {
        state.rawTab = tab.dataset.raw;
        for (const other of document.querySelectorAll(".tab-btn")) other.classList.toggle("active", other === tab);
        renderRawJson();
      });
    }
  }

  async function boot() {
    initEvents();
    $("chat-log").appendChild(el("div", { className: "chat-empty", text: "开始和 pasAgent Hub 对话。回答会作为任务记录落入编排存储。" }));
    if (state.token) {
      const ok = await connect(state.token, true);
      if (!ok) showLogin("");
    } else {
      showLogin("");
    }
    window.setInterval(() => {
      if (!state.principal) return;
      if (state.view === "tasks" || state.view === "workflows" || state.view === "dashboard") {
        refreshTasks(true);
      }
    }, 3000);
  }

  document.addEventListener("DOMContentLoaded", boot);
})();