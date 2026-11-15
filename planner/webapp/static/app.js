(function () {
  "use strict";
  var who = document.getElementById("who");
  var tg = window.Telegram && window.Telegram.WebApp;
  var initData = (tg && tg.initData) || new URLSearchParams(location.hash.slice(1)).get("tgWebAppData") || "";
  if (tg) tg.ready();
  fetch("/api/me", { headers: { Authorization: "tma " + initData } })
    .then(function (r) { return r.json().then(function (body) { return { ok: r.ok, body: body }; }); })
    .then(function (res) {
      if (!res.ok) { who.textContent = res.body.error || "…"; return; }
      who.textContent = (res.body.owner ? "владелец" : "…") + ": " + res.body.name;
    })
    .catch(function () { who.textContent = "сервер не ответил"; });
})();
