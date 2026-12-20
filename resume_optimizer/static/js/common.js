/* 公共交互：flash 自动消失、确认弹窗、防重复提交、下拉联动、diff 折叠、打印等 */
(function () {
  "use strict";

  function getCsrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  }
  window.getCsrfToken = getCsrfToken;

  // ① flash 自动淡出 + 关闭按钮 + 一次性临时密码滚动定位
  document.addEventListener("DOMContentLoaded", function () {
    var flashes = document.querySelectorAll(".flash");
    flashes.forEach(function (el) {
      var closeBtn = el.querySelector(".flash-close");
      if (closeBtn) {
        closeBtn.addEventListener("click", function () { el.remove(); });
      }
      setTimeout(function () {
        el.style.opacity = "0";
        setTimeout(function () { el.remove(); }, 400);
      }, 5000);
      if (el.textContent.indexOf("临时密码") !== -1) {
        el.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    });

    // ② 表单确认：form[data-confirm]
    document.querySelectorAll("form[data-confirm]").forEach(function (form) {
      form.addEventListener("submit", function (e) {
        if (form.dataset.confirmed === "1") { return; }
        var msg = form.getAttribute("data-confirm") || "确定执行该操作？";
        if (!window.confirm(msg)) {
          e.preventDefault();
          e.stopImmediatePropagation();
          return;
        }
        form.dataset.confirmed = "1";
      }, true);
    });

    // 链接确认：a[data-confirm]
    document.querySelectorAll("a[data-confirm]").forEach(function (link) {
      link.addEventListener("click", function (e) {
        var msg = link.getAttribute("data-confirm") || "确定执行该操作？";
        if (!window.confirm(msg)) { e.preventDefault(); }
      });
    });

    // ③ 防重复提交：提交按钮置灰并替换文案
    document.querySelectorAll("form").forEach(function (form) {
      form.addEventListener("submit", function (e) {
        if (e.defaultPrevented) { return; }
        // 延迟到其他校验/确认逻辑之后执行
        setTimeout(function () {
          if (e.defaultPrevented || form.dataset.confirmed === "0") { return; }
          form.querySelectorAll("button[type=submit], button:not([type])").forEach(function (btn) {
            var loadingText = btn.getAttribute("data-loading-text");
            if (loadingText) { btn.textContent = loadingText; }
            btn.disabled = true;
          });
        }, 0);
      });
    });

    // 自动提交下拉（对比/趋势/导出预览页的筛选）
    document.querySelectorAll("select.auto-submit").forEach(function (sel) {
      sel.addEventListener("change", function () {
        if (sel.form) { sel.form.submit(); }
      });
    });

    // ④ 下拉联动：简历 → 版本
    document.querySelectorAll("[data-filter-parent]").forEach(function (parent) {
      var child = document.querySelector("[data-filter-child]");
      if (!child) { return; }
      function filterVersions() {
        var rid = parent.value;
        var firstVisible = null;
        var selectedVisible = false;
        Array.prototype.forEach.call(child.options, function (opt) {
          var match = opt.getAttribute("data-resume-id") === rid;
          opt.hidden = !match;
          opt.disabled = !match;
          if (match) {
            if (!firstVisible) { firstVisible = opt; }
            if (opt.selected) { selectedVisible = true; }
          }
        });
        if (!selectedVisible && firstVisible) { firstVisible.selected = true; }
      }
      parent.addEventListener("change", filterVersions);
      filterVersions();
    });

    // diff 折叠展开/收起
    document.querySelectorAll(".js-expand-diff").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var target = btn.getAttribute("data-target");
        var rows = document.querySelectorAll('tr[data-fold="' + target + '"]');
        var expanded = btn.getAttribute("data-expanded") === "1";
        rows.forEach(function (row) { row.hidden = expanded; });
        if (expanded) {
          btn.setAttribute("data-expanded", "0");
          btn.textContent = "展开";
        } else {
          btn.setAttribute("data-expanded", "1");
          btn.textContent = "收起";
        }
      });
    });

    // 导出 PDF：window.print()
    var pdfBtn = document.getElementById("btn-export-pdf");
    if (pdfBtn) {
      pdfBtn.addEventListener("click", function () { window.print(); });
    }

    // 文件选择显示文件名
    var fileInput = document.getElementById("resume_file");
    if (fileInput) {
      fileInput.addEventListener("change", function () {
        var hint = document.getElementById("selected-file-name");
        if (!hint) { return; }
        var name = fileInput.files && fileInput.files[0] ? fileInput.files[0].name : "";
        hint.textContent = name ? ("已选择：" + name) : "";
      });
    }
  });
})();
