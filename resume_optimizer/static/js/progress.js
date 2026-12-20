/* 分析进度页轮询：立即查询 + 每 1.5s 轮询，失败后展示原因与重试入口 */
(function () {
  "use strict";

  var root = document.getElementById("progress-root");
  if (!root) { return; }

  var analysisId = root.getAttribute("data-id");
  var status = root.getAttribute("data-status");
  var elapsed = parseInt(root.getAttribute("data-elapsed") || "0", 10) || 0;
  var canRetry = root.getAttribute("data-can-retry") === "true";
  var redirectUrl = root.getAttribute("data-redirect-url") || "";
  var errorMsg = root.getAttribute("data-error-msg") || "";

  var statusTextEl = document.getElementById("progress-status-text");
  var elapsedEl = document.getElementById("progress-elapsed");
  var iconEl = document.getElementById("progress-icon");
  var errorBox = document.getElementById("progress-error");
  var errorMsgEl = document.getElementById("progress-error-msg");
  var retryWrap = document.getElementById("progress-retry-wrap");

  var polling = true;
  var networkFailures = 0;
  var localTimer = null;
  var pollTimer = null;

  var LABELS = {
    pending: "排队等待中…",
    processing: "AI 正在分析简历…",
    success: "分析完成，正在跳转…",
    failed: "分析失败"
  };

  if (status === "success" && redirectUrl) {
    window.location.replace(redirectUrl);
    return;
  }

  function updateElapsed(seconds) {
    elapsed = Math.max(0, seconds);
    if (elapsedEl) { elapsedEl.textContent = String(elapsed); }
  }

  updateElapsed(elapsed);
  localTimer = setInterval(function () {
    if (polling) { updateElapsed(elapsed + 1); }
  }, 1000);

  function showFailure(msg) {
    polling = false;
    if (localTimer) { clearInterval(localTimer); }
    if (statusTextEl) { statusTextEl.textContent = "分析失败"; }
    if (iconEl) { iconEl.textContent = "⚠️"; }
    if (errorBox) { errorBox.hidden = false; }
    if (errorMsgEl) { errorMsgEl.textContent = msg || "分析失败，请重试"; }
    if (retryWrap) {
      if (canRetry) { retryWrap.hidden = false; } else { retryWrap.hidden = true; }
    }
  }

  function handleData(data) {
    status = data.status;
    updateElapsed(data.elapsed_seconds || 0);
    if (statusTextEl) { statusTextEl.textContent = LABELS[status] || status; }
    if (status === "success") {
      polling = false;
      if (localTimer) { clearInterval(localTimer); }
      if (iconEl) { iconEl.textContent = "✅"; }
      window.location.href = data.redirect_url || redirectUrl;
      return;
    }
    if (status === "failed") {
      canRetry = !!data.can_retry;
      showFailure(data.error_msg || errorMsg);
      return;
    }
    if (iconEl) { iconEl.textContent = "⏳"; }
    scheduleNext(1500);
  }

  function scheduleNext(delay) {
    if (!polling) { return; }
    if (pollTimer) { clearTimeout(pollTimer); }
    pollTimer = setTimeout(poll, delay);
  }

  function poll() {
    if (!polling) { return; }
    fetch("/api/analysis/" + encodeURIComponent(analysisId) + "/status", {
      method: "GET",
      credentials: "same-origin",
      headers: { "Accept": "application/json", "X-CSRF-Token": window.getCsrfToken ? window.getCsrfToken() : "" }
    }).then(function (resp) {
      if (resp.status === 401) {
        polling = false;
        window.location.href = "/login";
        return null;
      }
      if (resp.status === 404) {
        polling = false;
        showFailure("记录不存在或已删除");
        return null;
      }
      if (!resp.ok) {
        throw new Error("http " + resp.status);
      }
      networkFailures = 0;
      return resp.json();
    }).then(function (data) {
      if (!data || !polling) { return; }
      handleData(data);
    }).catch(function () {
      networkFailures += 1;
      if (networkFailures >= 5) {
        showFailure("网络异常，请检查连接后刷新页面");
        return;
      }
      scheduleNext(3000);
    });
  }

  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && polling) {
      poll();
    }
  });

  // 若初始已经是失败状态，直接用页面数据展示
  if (status === "failed") {
    showFailure(errorMsg);
  } else {
    poll();
  }
})();
