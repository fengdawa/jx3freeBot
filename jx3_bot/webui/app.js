"use strict";
const $ = id => document.getElementById(id);
let key = "", revision = "", dirty = false;
const lists = ["admin_ids", "allowed_group_ids", "allowed_private_ids"];
const toggles = ["private_enabled", "group_require_at"];
const names = {
  expected_self_id: "机器人 QQ 号", admin_ids: "管理员 QQ 号",
  allowed_private_ids: "指定私聊 QQ 号", allowed_group_ids: "QQ 群号"
};
const errors = {
  auth: "助手管理密钥有误，请重新输入。", size: "名单太长，请缩短后重试。",
  conflict: "其他人已修改配置。请先复制你的修改，再重新读取。",
  storage: "配置写入失败，请检查服务器目录权限。",
  "web.access": "访问配置文件格式错误，请联系管理员。",
  origin: "请通过本机访问链接打开页面。"
};

function note(message, failed = false) {
  $("note").textContent = message;
  $("note").classList.toggle("error", failed);
}
function ids(id) {
  return [...new Set($(id).value.split(/[\s,，、;；]+/).filter(Boolean))];
}
function update() {
  const off = !$("private_enabled").checked;
  const inherit = $("inherit").checked;
  $("inherit").disabled = off;
  $("allowed_private_ids").disabled = off || inherit;
  $("private_help").textContent = off ? "私聊已关闭。保存时会保留当前私聊规则。" :
    inherit ? "私聊名单随管理员名单同步。保存后将清除单独指定的名单。" :
    "仅名单内的账号可私聊，管理员也需列出。留空拒绝全部私聊。";
  const count = ids("allowed_group_ids").length;
  $("count").textContent = count ? "已选 " + count + " 个群" : "未开放群聊";
}
function values() {
  const result = {expected_self_id: $("expected_self_id").value.trim()};
  for (const field of lists) result[field] = ids(field);
  if ($("inherit").checked) result.allowed_private_ids = null;
  for (const field of toggles) result[field] = $(field).checked;
  for (const [field, label] of Object.entries(names)) {
    const list = field === "expected_self_id" ? [result[field]] : result[field];
    if (list && ((field === "admin_ids" && !list.length) || list.some(v => !/^[1-9][0-9]{0,19}$/.test(v)))) {
      $(field).focus();
      throw new Error(label + "格式不正确，请使用不以 0 开头的 1 到 20 位数字。");
    }
  }
  return result;
}
function status(data) {
  $("status").textContent = data.running === null ? "手动应用" :
    data.running ? "助手进程已运行" : "助手进程未运行";
  $("hint").textContent = data.apply ?
    "保存会启动或重启剑三助手。请先在 LLBot 登录 QQ，进程运行状态不代表 QQ 已在线。" :
    "保存后需手动启动或重启剑三助手。QQ 登录请前往 LLBot。";
  $("save").textContent = data.apply ? "保存并应用" : "保存设置";
}
function show(data) {
  const v = data.values;
  revision = data.revision;
  $("expected_self_id").value = v.expected_self_id;
  for (const field of lists) $(field).value = (v[field] || []).join("\n");
  for (const field of toggles) $(field).checked = v[field];
  $("inherit").checked = v.allowed_private_ids === null;
  $("login").hidden = true;
  $("logout").hidden = $("editor").hidden = false;
  $("key").value = "";
  dirty = false;
  update();
  status(data);
}
async function api(body) {
  const options = {headers: {Authorization: "Bearer " + key}, signal: AbortSignal.timeout(10000)};
  if (body) {
    options.method = "POST";
    options.body = JSON.stringify(body);
    options.headers["Content-Type"] = "application/json";
  }
  let response, data;
  try {
    response = await fetch("/api/access", options);
    data = await response.json();
  } catch {
    throw new Error("无法连接配置服务，请检查 SSH 隧道后重新读取。");
  }
  if (!response.ok) {
    const field = data.error.split(".").pop();
    throw new Error(errors[data.error] || (names[field] ? "请检查" + names[field] : "配置校验失败，请检查服务器配置文件。"));
  }
  return data;
}
async function load(save = false) {
  note("");
  $("save").disabled = $("reset").disabled = $("unlock").querySelector("button").disabled = true;
  try {
    const body = save ? {revision, values: values()} : null;
    $("editor").inert = true;
    const data = await api(body);
    show(data);
    if (save) {
      note(data.apply ? "配置已保存，已提交给系统应用。请在 QQ 中确认实际回复。" : "配置已保存，重启剑三助手后生效。");
      if (data.apply) setTimeout(async () => {
        try { status(await api()); } catch (e) { note(e.message, true); }
      }, 3000);
    }
  } catch (e) {
    note(e.message, true);
  } finally {
    $("editor").inert = false;
    $("save").disabled = $("reset").disabled = $("unlock").querySelector("button").disabled = false;
  }
}
$("unlock").onsubmit = event => {
  event.preventDefault();
  key = $("key").value.trim();
  load();
};
$("editor").oninput = () => { dirty = true; update(); note(""); };
$("editor").onsubmit = event => { event.preventDefault(); load(true); };
$("reset").onclick = () => { if (!dirty || confirm("放弃未保存的修改并重新读取？")) load(); };
$("logout").onclick = () => location.reload();
window.addEventListener("beforeunload", event => {
  if (dirty) { event.preventDefault(); event.returnValue = true; }
});
