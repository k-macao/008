(function () {
  "use strict";

  var box = document.getElementById("transmission-live");
  var meta = document.getElementById("live-meta");
  if (!box) return;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;"
      }[ch];
    });
  }

  function shortTime(value) {
    var text = String(value || "");
    return text ? text.slice(0, 16).replace("T", " ") : "--";
  }

  function render(data) {
    var errors = Array.isArray(data.errors) ? data.errors : [];
    var ai = data.ai || {};
    var cases = Array.isArray(data.cases) ? data.cases : [];
    meta.textContent = "UPDATED " + shortTime(data.as_of);

    var parts = [];
    parts.push(
      '<div class="live-meta-line">数据时间：' + esc(shortTime(data.as_of)) +
      " HKT" + (data.source_note ? " · " + esc(data.source_note) : "") + "</div>"
    );
    if (errors.length) {
      parts.push('<div class="live-error">数据缺口：' + esc(errors.join("; ").slice(0, 300)) + "</div>");
    }
    if (ai.text) {
      parts.push('<div class="live-meta-line"><b>AI 分析' + (ai.model ? "（" + esc(ai.model) + "）" : "") + "</b></div>");
      parts.push('<pre class="ai-analysis">' + esc(ai.text) + "</pre>");
    } else if (ai.error) {
      parts.push('<div class="live-error">AI 分析暂不可用：' + esc(ai.error) + "</div>");
    }
    if (cases.length) {
      parts.push('<div class="live-meta-line"><b>20 条实时匹配</b></div>');
      cases.forEach(function (item) {
        parts.push(
          '<div class="live-case">' +
          '<div class="live-case-title"><span class="live-case-no">' + esc(item.no) + "</span>" + esc(item.title) + "</div>" +
          '<div class="live-case-data">' + esc(item.data_line) + "</div>" +
          "</div>"
        );
      });
    }
    if (!parts.length) parts.push('<div class="live-error">暂无实时数据</div>');
    box.innerHTML = parts.join("");
  }

  fetch("data/transmission_live.json", { cache: "no-store" })
    .then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    })
    .then(render)
    .catch(function (error) {
      meta.textContent = "NO DATA";
      box.innerHTML = '<div class="live-error">实时数据尚未生成（' + esc(error.message || error) + "）</div>";
    });
})();
