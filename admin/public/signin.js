const ERRORS = {
  wrong_code: "That code is not right, or it was already used. Wait for the next one.",
  locked: "Too many wrong codes. Try again later.",
  start_again: "That took too long. Continue with Google again.",
  wrong_account: "This Google account cannot sign in here.",
};
const FROM_THE_START = ["start_again", "wrong_account"];
const get = (id) => document.getElementById(id);
const form = get("form");
const send = form.querySelector("button");

function step(second) {
  get("google").hidden = second;
  form.hidden = !second;
  get("title").textContent = second ? "Enter your code" : "Sign in";
  get("lead").textContent = second ? "Open your authenticator app and type the code for Gheymat Admin." : "Only the owner can sign in here.";
  if (second) get("code").focus();
}

const answer = new URLSearchParams(location.hash.slice(1));
const credential = answer.get("id_token");
if (location.hash) history.replaceState(null, "", "/signin");
if (credential) step(true);
else if (answer.has("error") && answer.get("error") !== "access_denied") get("error").textContent = "Google could not sign you in. Try again.";

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (send.disabled) return;
  send.disabled = true;
  get("error").textContent = "";
  try {
    const body = JSON.stringify({ credential, code: get("code").value.replace(/\s/g, "") });
    const response = await fetch("/api/session", { method: "POST", headers: { "content-type": "application/json" }, body });
    if (response.ok) return location.replace("/");
    const { error } = await response.json();
    if (FROM_THE_START.includes(error)) step(false);
    get("error").textContent = ERRORS[error] ?? "That did not work. Try again.";
  } catch {
    get("error").textContent = "No connection. Try again.";
  }
  get("code").value = "";
  send.disabled = false;
});
