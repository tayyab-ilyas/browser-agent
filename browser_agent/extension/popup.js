const $ = (id) => document.getElementById(id);

function show({ status, lastError }) {
  $("status").dataset.s = status;
  $("status").textContent = `Status: ${status}`;
  $("err").textContent = lastError || "";
}

chrome.runtime.onMessage.addListener((msg) => { if (msg.type === "status") show(msg); });

(async () => {
  const { token, port } = await chrome.storage.local.get(["token", "port"]);
  if (token) $("token").placeholder = "saved (paste a new one to replace it)";
  if (port) $("port").value = port;
  show(await chrome.runtime.sendMessage({ type: "getStatus" }));
})();

$("save").addEventListener("click", async () => {
  const token = $("token").value.trim();
  const port = Number($("port").value) || null;
  const update = {};
  if (token) update.token = token;
  if (port && (port < 1024 || port > 65535)) { $("err").textContent = "Port must be 1024–65535."; return; }
  update.port = port;
  await chrome.storage.local.set(update); // the service worker reconnects on change
  $("token").value = "";
  if (token) $("token").placeholder = "saved (paste a new one to replace it)";
});

$("connect").addEventListener("click", () => chrome.runtime.sendMessage({ type: "connect" }));
