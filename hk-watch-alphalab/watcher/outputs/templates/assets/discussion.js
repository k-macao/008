(function () {
  "use strict";

  var resultBox = document.getElementById("council-result");
  var voteBox = document.getElementById("council-votes");
  var timeBox = document.getElementById("council-time");
  var countBox = document.getElementById("vote-count");
  var libraryBox = document.getElementById("english-library");

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  function render(data) {
    var votes = Array.isArray(data.votes) ? data.votes : [];
    var counts = data.counts || {};
    var valid = Number(data.valid_votes) || 0;
    var quality = data.data_quality || "";
    timeBox.textContent = "数据时间 " + String(data.as_of || "--").replace("T", " ").slice(0, 16) + " HKT";
    countBox.textContent = valid + " 张有效票 · 候补补位 " + (Number(data.reserve_used) || 0) + " 席";

    var resultHtml = '<div class="council-decision"><span class="council-decision-label">合议状态</span>' +
      '<strong>' + esc(data.decision || "暂未形成结论") + "</strong></div>" +
      '<div class="council-counts">' +
      '<span class="vote-pill bullish">偏积极 ' + (counts.bullish || 0) + "</span>" +
      '<span class="vote-pill neutral">中性观察 ' + (counts.neutral || 0) + "</span>" +
      '<span class="vote-pill cautious">偏谨慎 ' + (counts.cautious || 0) + "</span>" +
      '<span class="vote-pill abstain">弃权 ' + (counts.abstain || 0) + "</span></div>";
    var coverage = Array.isArray(data.evidence_coverage) ? data.evidence_coverage : [];
    if (coverage.length) {
      resultHtml += '<div class="council-coverage"><b>本轮数据：</b>' + coverage.map(esc).join(" · ") + "</div>";
    }
    resultHtml += '<div class="council-quality">原席位弃权 ' + (Number(data.primary_abstentions) || 0) + ' 席；英文候补补位 ' + (Number(data.reserve_used) || 0) + ' 席。' + esc(quality) + "</div>";
    resultBox.innerHTML = resultHtml;

    voteBox.innerHTML = votes.map(function (vote) {
      var evidence = Array.isArray(vote.evidence) ? vote.evidence : [];
      var items = evidence.map(function (item) { return "<li>" + esc(item) + "</li>"; }).join("");
      return '<article class="council-vote">' +
        (vote.reserve ? '<div class="council-reserve-label">英文候补 · 补位：' + esc(vote.replaces) + '</div>' : '') +
        '<div class="council-vote-head"><div><h2>' + esc(vote.name) + "</h2><div class=\"council-style\">" + esc(vote.style) + "</div></div>" +
        '<span class="vote-pill ' + esc(vote.stance) + '">' + esc(vote.label) + "</span></div>" +
        '<p class="council-reason">' + esc(vote.reason) + "</p>" +
        (items ? '<ul class="council-evidence">' + items + "</ul>" : "") +
        "</article>";
    }).join("");

    var library = Array.isArray(data.english_library) ? data.english_library : [];
    libraryBox.innerHTML = library.map(function (profile) {
      return '<article class="library-entry"><div class="library-head"><b>' + esc(profile.name) +
        '</b><span class="library-status">' + esc(profile.status) + '</span></div>' +
        '<div class="council-style">' + esc(profile.style) + '</div>' +
        '<div class="library-note">' + esc(profile.basis) + '。' + esc(profile.availability_note) + '</div></article>';
    }).join("");

    var protocol = Array.isArray(data.protocol) ? data.protocol : [];
    if (protocol.length) {
      document.getElementById("council-protocol").innerHTML = protocol.map(function (line) {
        return "<li>" + esc(line) + "</li>";
      }).join("");
    }
    document.getElementById("council-disclaimer").textContent = data.disclaimer || "";
  }

  fetch("data/investment_council.json", { cache: "no-store" })
    .then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.json();
    })
    .then(render)
    .catch(function () {
      timeBox.textContent = "尚无本轮结果";
      resultBox.innerHTML = '<div class="empty">七席讨论在下一次自动推送周期生成。生成后，这里会展示各席位投票、证据与弃权理由。</div>';
      voteBox.innerHTML = "";
    });
})();
