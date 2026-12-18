(() => {
  const TOKEN_KEY = "unison_widget_visitor_token";
  const CONV_KEY = "unison_widget_conv_id";
  const NAME_KEY = "unison_widget_name";
  const EMAIL_KEY = "unison_widget_email";

  const baseUrl = (document.currentScript && document.currentScript.dataset.apiUrl) || location.origin;
  let visitorToken = localStorage.getItem(TOKEN_KEY) || localStorage.getItem("socify_widget_visitor_token") || "";
  let convId = localStorage.getItem(CONV_KEY) || localStorage.getItem("socify_widget_conv_id") || "";
  let ws = null;

  const style = document.createElement("style");
  style.textContent = `
    #unison-bubble { position:fixed; right:24px; bottom:24px; width:58px; height:58px; border-radius:18px;
      border:none; background:#3B4FE4; color:#fff; cursor:pointer; display:grid; place-items:center;
      box-shadow:0 12px 28px rgba(59,79,228,.38); z-index:9999; transition:transform 140ms ease, background 140ms ease; }
    #unison-bubble:hover { transform:translateY(-2px); background:#2F40C9; }
    #unison-box { position:fixed; right:24px; bottom:94px; width:350px; max-width:92vw; height:470px;
      background:#FAF9F6; color:#14181F; border:1px solid #E6E4DD; border-radius:18px; display:none;
      flex-direction:column; overflow:hidden; box-shadow:0 20px 50px rgba(20,24,31,.18);
      font-family:"Inter",system-ui,sans-serif; z-index:9999; }
    #unison-box.open { display:flex; }
    #unison-head { background:#3B4FE4; color:#fff; padding:14px 16px; display:flex; justify-content:space-between; align-items:center; }
    #unison-head strong { font-size:15px; display:block; }
    #unison-head span { font-size:12px; opacity:.85; }
    #unison-msgs { flex:1; overflow-y:auto; padding:14px; display:flex; flex-direction:column; gap:8px; }
    .uw-msg { max-width:82%; padding:9px 12px; border-radius:14px; font-size:13.5px; line-height:1.45; }
    .uw-in { background:#3B4FE4; color:#fff; align-self:flex-end; border-bottom-right-radius:4px; }
    .uw-out { background:#FFFFFF; color:#14181F; border:1px solid #E6E4DD; align-self:flex-start; border-bottom-left-radius:4px; }
    #unison-pre { padding:8px 12px; display:flex; gap:6px; border-bottom:1px solid #E6E4DD; background:#fff; }
    #unison-pre input, #unison-form input { flex:1; background:#F3F2ED; color:#14181F; border:1px solid transparent; border-radius:9px; padding:7px 9px; font-size:12.5px; outline:none; }
    #unison-pre input:focus, #unison-form input:focus { background:#fff; border-color:#3B4FE4; }
    #unison-form { display:flex; gap:6px; padding:10px 12px; border-top:1px solid #E6E4DD; background:#fff; }
    #unison-form button { background:#3B4FE4; color:#fff; border:none; border-radius:9px; padding:7px 14px; font-weight:600; font-size:13px; cursor:pointer; }
  `;
  document.head.appendChild(style);

  const root = document.createElement("div");
  root.innerHTML = `
    <button id="unison-bubble" aria-label="Chat with Unison">
      <img src="${baseUrl}/static/assets/unison-logo.svg" alt="Chat" width="32" height="32" style="border-radius:9px;pointer-events:none;" />
    </button>
    <div id="unison-box" role="dialog" aria-label="Unison Support Chat">
      <div id="unison-head">
        <div><strong>Unison Support</strong><span>Every channel, one voice.</span></div>
        <button id="unison-close" style="background:none;border:none;color:#fff;cursor:pointer;font-size:18px;opacity:.9;">✕</button>
      </div>
      <div id="unison-pre">
        <input id="uw-name" placeholder="Your name" />
        <input id="uw-email" placeholder="Email (optional)" type="email" />
      </div>
      <div id="unison-msgs"></div>
      <form id="unison-form">
        <input id="uw-input" placeholder="Write a message..." required />
        <button type="submit">Send</button>
      </form>
    </div>
  `;
  document.body.appendChild(root);

  const box = root.querySelector("#unison-box");
  const msgsEl = root.querySelector("#unison-msgs");
  const nameEl = root.querySelector("#uw-name");
  const emailEl = root.querySelector("#uw-email");
  nameEl.value = localStorage.getItem(NAME_KEY) || "";
  emailEl.value = localStorage.getItem(EMAIL_KEY) || "";

  const seenIds = new Set();
  function appendMsg(m) {
    if (!m || seenIds.has(m.id) || m.is_internal_note) return;
    seenIds.add(m.id);
    const div = document.createElement("div");
    div.className = "uw-msg " + (m.direction === "inbound" ? "uw-in" : "uw-out");
    div.textContent = m.body;
    msgsEl.appendChild(div);
    msgsEl.scrollTop = msgsEl.scrollHeight;
  }

  function connectWS() {
    if (!convId || ws) return;
    const proto = baseUrl.startsWith("https") ? "wss" : "ws";
    const host = baseUrl.replace(/^https?:\/\//, "");
    ws = new WebSocket(`${proto}://${host}/ws/widget?visitor_token=${encodeURIComponent(visitorToken)}&conversation_id=${encodeURIComponent(convId)}`);
    ws.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.type === "message.created") appendMsg(data.message);
      } catch {}
    };
    ws.onclose = () => { ws = null; };
  }

  async function initSession() {
    const res = await fetch(`${baseUrl}/api/widget/session`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visitor_token: visitorToken || null, name: nameEl.value || null, email: emailEl.value || null }),
    });
    const data = await res.json();
    visitorToken = data.visitor_token;
    localStorage.setItem(TOKEN_KEY, visitorToken);
    if (data.conversation_id) {
      convId = data.conversation_id;
      localStorage.setItem(CONV_KEY, convId);
      connectWS();
    }
    (data.messages || []).forEach(appendMsg);
  }

  root.querySelector("#unison-bubble").addEventListener("click", () => {
    box.classList.toggle("open");
    if (box.classList.contains("open")) initSession();
  });
  root.querySelector("#unison-close").addEventListener("click", () => box.classList.remove("open"));

  root.querySelector("#unison-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = root.querySelector("#uw-input");
    const body = input.value.trim();
    if (!body) return;
    localStorage.setItem(NAME_KEY, nameEl.value.trim());
    localStorage.setItem(EMAIL_KEY, emailEl.value.trim());
    input.value = "";
    const res = await fetch(`${baseUrl}/api/widget/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        visitor_token: visitorToken,
        name: nameEl.value.trim() || "Website Visitor",
        email: emailEl.value.trim() || null,
        body,
        client_message_id: (crypto.randomUUID ? crypto.randomUUID() : String(Date.now())),
      }),
    });
    const data = await res.json();
    if (data.conversation_id && !convId) {
      convId = data.conversation_id;
      localStorage.setItem(CONV_KEY, convId);
    }
    appendMsg(data.message);
    connectWS();
  });
})();
