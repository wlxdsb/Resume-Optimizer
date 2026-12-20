/* 表单增强：字数统计、密码一致性提示、模板自动填充、样式 JSON 校验 */
(function () {
  "use strict";

  function updateCounter(counter) {
    var target = document.querySelector(counter.getAttribute("data-target"));
    if (!target) { return true; }
    var min = parseInt(counter.getAttribute("data-min") || "0", 10);
    var max = parseInt(counter.getAttribute("data-max") || "20000", 10);
    var len = (target.value || "").length;
    var ok = len >= min && len <= max;
    var form = target.closest("form");
    // 新建简历页支持“上传文件”与“粘贴文本”二选一：已选择文件时不应因文本框为空禁用提交
    var fileInput = form ? form.querySelector('input[type="file"]') : null;
    var hasFile = !!(fileInput && fileInput.files && fileInput.files.length > 0);
    if (!ok && hasFile) { ok = true; }
    if (counter.classList.contains("char-counter")) {
      if (counter.getAttribute("data-min") === "0" && counter.getAttribute("data-max") === "5000") {
        counter.textContent = len + "/" + max;
      } else if (counter.getAttribute("data-min") === "1" && counter.getAttribute("data-max") === "100") {
        counter.textContent = len + "/" + max;
      } else {
        counter.textContent = len + " 字（需 " + min + "~" + max + " 字）";
      }
    }
    counter.classList.toggle("field-error", !ok && !hasFile);
    if (form) {
      var submit = form.querySelector("button[type=submit]");
      if (submit) {
        submit.disabled = !ok;
      }
    }
    return ok;
  }

  function updatePasswordHint() {
    var form = document.querySelector('form[data-validate="register"], form[data-validate="password"]');
    if (!form) { return; }
    var pwd = form.querySelector('input[name="password"], input[name="new_password"]');
    var confirm = form.querySelector('input[name="confirm_password"]');
    var hint = form.querySelector("#password-match-hint");
    if (!pwd || !confirm || !hint) { return; }
    var p = pwd.value || "";
    var c = confirm.value || "";
    if (!c) { hint.textContent = ""; return; }
    if (p === c) {
      hint.textContent = "两次输入的密码一致";
      hint.classList.remove("field-error");
    } else {
      hint.textContent = "两次输入的密码不一致";
      hint.classList.add("field-error");
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    // 字数统计
    document.querySelectorAll(".char-counter").forEach(function (counter) {
      var target = document.querySelector(counter.getAttribute("data-target"));
      if (!target) { return; }
      target.addEventListener("input", function () { updateCounter(counter); });
      var form = target.closest("form");
      var fileInput = form ? form.querySelector('input[type="file"]') : null;
      if (fileInput) {
        fileInput.addEventListener("change", function () { updateCounter(counter); });
      }
      updateCounter(counter);
    });

    // 自适应高度
    document.querySelectorAll("textarea[data-autosize]").forEach(function (ta) {
      function resize() {
        ta.style.height = "auto";
        ta.style.height = Math.max(ta.scrollHeight, 220) + "px";
      }
      ta.addEventListener("input", resize);
      resize();
    });

    // 密码一致性提示
    document.querySelectorAll('form[data-validate="register"], form[data-validate="password"]').forEach(function (form) {
      form.addEventListener("input", updatePasswordHint);
      form.addEventListener("submit", function (e) {
        var pwd = form.querySelector('input[name="password"], input[name="new_password"]');
        var confirm = form.querySelector('input[name="confirm_password"]');
        if (pwd && confirm && pwd.value !== confirm.value) {
          e.preventDefault();
          updatePasswordHint();
          window.alert("两次输入的密码不一致");
        }
      });
    });

    // 岗位模板选择自动填充
    var jobSelect = document.getElementById("job-template-select");
    if (jobSelect) {
      var targetJob = document.getElementById("target_job");
      var jdText = document.getElementById("jd_text");
      var hiddenId = document.getElementById("job_template_id");
      var hiddenScope = document.getElementById("template_scope");
      var hint = document.getElementById("template-hint");
      function applyTemplate() {
        var opt = jobSelect.options[jobSelect.selectedIndex];
        var scope = opt ? (opt.getAttribute("data-scope") || "") : "";
        var id = opt ? (opt.getAttribute("data-id") || "") : "";
        if (hiddenId) { hiddenId.value = id; }
        if (hiddenScope) { hiddenScope.value = scope; }
        if (scope && opt) {
          if (targetJob) {
            targetJob.value = opt.getAttribute("data-title") || "";
            targetJob.dispatchEvent(new Event("input", { bubbles: true }));
          }
          if (jdText) {
            jdText.value = opt.getAttribute("data-jd") || "";
            jdText.dispatchEvent(new Event("input", { bubbles: true }));
          }
          if (hint) { hint.textContent = "已带入模板，可继续修改"; }
        } else {
          if (hint) { hint.textContent = ""; }
        }
      }
      jobSelect.addEventListener("change", applyTemplate);
    }

    // 样式 JSON 实时校验
    document.querySelectorAll('form[data-validate="style-json"]').forEach(function (form) {
      var textarea = form.querySelector(".style-json-input");
      var hint = form.querySelector(".json-hint");
      if (!textarea || !hint) { return; }
      function validate() {
        try {
          var parsed = JSON.parse(textarea.value);
          if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            hint.textContent = "JSON 格式正确";
            hint.classList.remove("field-error");
            return true;
          }
          hint.textContent = "样式配置 JSON 不合法：顶层必须为对象";
          hint.classList.add("field-error");
          return false;
        } catch (err) {
          hint.textContent = "样式配置 JSON 不合法：无法解析为 JSON";
          hint.classList.add("field-error");
          return false;
        }
      }
      textarea.addEventListener("input", validate);
      form.addEventListener("submit", function (e) {
        if (!validate()) {
          e.preventDefault();
          e.stopImmediatePropagation();
        }
      }, true);
    });

    // 采纳改写未勾选提示
    var adoptForm = document.getElementById("adopt-form");
    if (adoptForm) {
      adoptForm.addEventListener("submit", function (e) {
        var checked = adoptForm.querySelectorAll('input[name="rewrite_indices"]:checked');
        if (!checked.length) {
          e.preventDefault();
          e.stopImmediatePropagation();
          window.alert("请至少选择一条改写示范");
        }
      }, true);
    }
  });
})();
