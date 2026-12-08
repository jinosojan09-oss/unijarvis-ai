"use strict";

const $ = (id) => document.getElementById(id);
const auth = $("auth-form");
const editor = $("post-form");
const assistant = $("assistant-form");
let register = false;
let state;
let editing = null;
let proposal = null;

async function api(path, data) {
  const options = data === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-UniJarvis": "1"},
    body: JSON.stringify(data),
  };
  const response = await fetch("/api/" + path, options);
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || "Request failed.");
    error.status = response.status;
    throw error;
  }
  return result;
}

function status(message, error = false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}

function showAuth() {
  state = undefined;
  proposal = null;
  $("answer").hidden = true;
  $("confirm").hidden = true;
  $("dashboard").hidden = true;
  $("account").hidden = true;
  $("auth").hidden = false;
  $("link-code").textContent = "";
  $("telegram-link").hidden = true;
  assistant.reset();
  $("posts").replaceChildren();
  $("activity-list").replaceChildren();
  resetEditor();
}

async function run(button, task) {
  button.disabled = true;
  status("");
  try {
    await task();
  } catch (error) {
    if (error.status === 401 && state) showAuth();
    status(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function node(tag, value, className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

function today() {
  const parts = new Intl.DateTimeFormat("en", {timeZone: state.timezone, year: "numeric", month: "2-digit", day: "2-digit"}).formatToParts(new Date());
  const part = (kind) => parts.find(({type}) => type === kind).value;
  return [part("year"), part("month"), part("day")].join("-");
}

function updatePostFields() {
  const homework = editor.elements.kind.value === "homework";
  $("due-field").hidden = !homework;
  editor.elements.due.required = homework;
  $("file-field").hidden = !homework || Boolean(editing);
}

function resetEditor() {
  editing = null;
  editor.reset();
  editor.elements.kind.disabled = false;
  $("editor-title").textContent = "Publish a post";
  $("publish").textContent = "Publish";
  $("cancel-edit").hidden = true;
  updatePostFields();
}

function editPost(post) {
  editing = post.id;
  for (const key of ["kind", "title", "body", "due"]) editor.elements[key].value = post[key] || "";
  editor.elements.kind.disabled = true;
  $("editor-title").textContent = "Edit post";
  $("publish").textContent = "Save changes";
  $("cancel-edit").hidden = false;
  updatePostFields();
  $("editor").scrollIntoView();
  editor.elements.title.focus({preventScroll: true});
}

function renderPosts() {
  const filter = $("filter").value;
  const posts = state.posts.filter((post) => filter === "all" || post.kind === filter);
  if (filter === "homework") posts.sort((a, b) => a.due.localeCompare(b.due));
  const articles = posts.map((post) => {
    const article = node("article", "");
    article.append(node("span", post.kind === "homework" ? "Homework" : "Announcement", "tag"));
    article.append(node("h3", post.title), node("p", post.body));
    if (post.due) article.append(node("p", "Due " + post.due, "meta"));
    if (post.filename) {
      const link = node("a", "Download " + post.filename);
      link.href = "/api/file/" + encodeURIComponent(post.id);
      article.append(link);
    }
    if (post.editable) {
      const actions = node("div", "", "actions");
      const edit = node("button", "Edit", "secondary");
      const remove = node("button", "Delete", "danger");
      edit.onclick = () => editPost(post);
      remove.onclick = () => {
        if (!window.confirm("Delete “" + post.title + "”?")) return;
        return run(remove, async () => {
          await api("post", {action: "delete", id: post.id});
          if (editing === post.id) resetEditor();
          await refresh();
          status("Post deleted.");
        });
      };
      actions.append(edit, remove);
      article.append(actions);
    }
    return article;
  });
  $("posts").replaceChildren(...(articles.length ? articles : [node("p", "No posts to show.", "meta")]));
}

async function refresh() {
  state = await api("dashboard");
  $("auth").hidden = true;
  $("account").hidden = false;
  $("dashboard").hidden = false;
  $("identity").textContent = state.email;
  $("dashboard-title").textContent = state.role === "professor" ? "Professor dashboard" : "Student dashboard";
  $("editor").hidden = state.role !== "professor";
  $("open-count").textContent = state.posts.filter((post) => post.due && post.due >= today()).length;
  $("announcement-count").textContent = state.posts.filter((post) => post.kind === "announcement").length;
  const selected = $("agents").value || "auto";
  $("agents").replaceChildren(new Option("Choose automatically", "auto"),
    ...Object.entries(state.agents).map(([key, label]) => new Option(label, key)));
  $("agents").value = selected in state.agents ? selected : "auto";
  $("ask").textContent = state.ai ? "Ask UniJarvis" : "AI setup pending";
  $("telegram-info").textContent = state.linked ? "Your Telegram account is connected." :
    state.bot ? "Connect your account to send course requests from Telegram." :
      "Telegram is awaiting bot configuration.";
  $("link").textContent = state.linked ? "Disconnect Telegram" : "Link Telegram";
  $("link").hidden = !state.linked && !state.bot;
  const entries = state.activity.map((item) => {
    const agent = item.action.startsWith("agent:") ? state.agents[item.action.substring(6)] : null;
    const label = agent ? "AI · " + agent : item.action.replaceAll("_", " ");
    return node("li", label + " · " + item.channel + " · " + new Date(item.created * 1000).toLocaleString());
  });
  $("activity-list").replaceChildren(...(entries.length ? entries : [node("li", "No activity yet.")]));
  renderPosts();
}

$("toggle-auth").onclick = () => {
  register = !register;
  $("registration").hidden = !register;
  $("auth-title").textContent = register ? "Create an account" : "Sign in";
  $("auth-submit").textContent = register ? "Register" : "Sign in";
  $("toggle-auth").textContent = register ? "Back to sign in" : "Create an account";
  auth.elements.password.minLength = register ? 12 : 1;
  auth.elements.password.autocomplete = register ? "new-password" : "current-password";
  status("");
};

auth.onsubmit = (event) => {
  event.preventDefault();
  return run($("auth-submit"), async () => {
    await api(register ? "register" : "login", Object.fromEntries(new FormData(auth)));
    auth.reset();
    await refresh();
  });
};
$("logout").onclick = () => run($("logout"), async () => {
  await api("logout", {});
  showAuth();
});
$("filter").onchange = renderPosts;
$("cancel-edit").onclick = resetEditor;
editor.elements.kind.onchange = updatePostFields;
editor.onsubmit = (event) => {
  event.preventDefault();
  return run($("publish"), async () => {
    const {title, body, due, kind, file} = editor.elements;
    const data = {action: editing ? "edit" : kind.value, title: title.value, body: body.value, due: due.value};
    if (editing) data.id = editing;
    if (!editing && kind.value === "homework" && file.files[0]) {
      const attachment = file.files[0];
      if (attachment.size > 2 * 1024 * 1024) throw new Error("Attachments must be 2 MB or smaller.");
      const encoded = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = () => reject(new Error("Could not read the attachment."));
        reader.readAsDataURL(attachment);
      });
      data.filename = attachment.name;
      data.attachment = encoded;
    }
    await api("post", data);
    resetEditor();
    await refresh();
    status("Post saved.");
  });
};
assistant.onsubmit = (event) => {
  event.preventDefault();
  return run($("ask"), async () => {
    proposal = null;
    $("confirm").hidden = true;
    $("answer").hidden = true;
    const result = await api("assist", Object.fromEntries(new FormData(assistant)));
    $("answer").textContent = result.answer;
    $("answer").hidden = false;
    proposal = result.proposal;
    $("confirm").hidden = !proposal;
    await refresh();
  });
};
$("confirm").onclick = () => run($("confirm"), async () => {
  await api("confirm", {proposal});
  proposal = null;
  $("confirm").hidden = true;
  await refresh();
  status("AI draft published.");
});
$("link").onclick = () => run($("link"), async () => {
  if (state.linked) {
    await api("unlink", {});
    $("telegram-link").hidden = true;
    await refresh();
    return;
  }
  const {code, bot} = await api("link", {});
  $("link-code").textContent = "/link " + code;
  $("telegram-link").hidden = false;
  $("open-bot").hidden = !/^[a-z0-9_]{5,32}$/i.test(bot);
  if (!$("open-bot").hidden) $("open-bot").href = "https://t.me/" + bot + "?start=" + encodeURIComponent(code);
  status("This link code expires in ten minutes. Refresh the dashboard after connecting.");
});

refresh().catch((error) => {
  showAuth();
  if (error.status !== 401) status(error.message, true);
});

