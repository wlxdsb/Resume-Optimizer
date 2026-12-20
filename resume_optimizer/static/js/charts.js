/* 图表模块：读取 json_script 注入的数据，使用 ECharts 渲染；ECharts 未加载时降级为文本 */
(function () {
  "use strict";

  var chartInstances = [];

  function readJson(id) {
    var el = document.getElementById(id);
    if (!el) { return null; }
    try { return JSON.parse(el.textContent || "null"); } catch (e) { return null; }
  }

  function hasEcharts() {
    return typeof window.echarts !== "undefined" && window.echarts && typeof window.echarts.init === "function";
  }

  function fallback(el, text) {
    if (!el) { return; }
    el.innerHTML = "";
    var pre = document.createElement("pre");
    pre.className = "chart-fallback";
    pre.textContent = text;
    el.appendChild(pre);
    el.style.height = "auto";
  }

  function mount(el, option) {
    if (!el || !hasEcharts()) { return null; }
    var chart = window.echarts.init(el);
    chart.setOption(option);
    chartInstances.push(chart);
    return chart;
  }

  function initRadar(el, data) {
    if (!el) { return; }
    if (!data || !data.indicators) { return; }
    if (!hasEcharts()) {
      var lines = data.indicators.map(function (name, i) {
        return name + "：" + ((data.values && data.values[i]) || 0);
      });
      fallback(el, lines.join("\n"));
      return;
    }
    mount(el, {
      tooltip: { trigger: "item" },
      radar: {
        indicator: data.indicators.map(function (name) { return { name: name, max: 100 }; }),
        radius: "65%"
      },
      series: [{
        type: "radar",
        data: [{ value: data.values || [], name: "当前评分", areaStyle: { opacity: 0.2 } }]
      }]
    });
  }

  function initCompareRadar(el, data) {
    if (!el || !data) { return; }
    var names = ["岗位匹配度", "经历表述", "技能呈现", "结构规范"];
    if (!hasEcharts()) {
      var text = "A " + data.a.label + "：" + (data.a.score == null ? "未分析" : data.a.score) +
        "\nB " + data.b.label + "：" + (data.b.score == null ? "未分析" : data.b.score);
      fallback(el, text);
      return;
    }
    mount(el, {
      tooltip: { trigger: "item" },
      legend: { data: [data.a.label, data.b.label], bottom: 0 },
      radar: {
        indicator: names.map(function (n) { return { name: n, max: 100 }; }),
        radius: "62%"
      },
      series: [{
        type: "radar",
        data: [
          { value: data.a.dimensions.map(function (v) { return v == null ? 0 : v; }), name: data.a.label },
          { value: data.b.dimensions.map(function (v) { return v == null ? 0 : v; }), name: data.b.label }
        ]
      }]
    });
  }

  function initTrend(el, data) {
    if (!el || !data) { return; }
    var points = data.points || [];
    if (!points.length) { return; }
    var names = ["岗位匹配度", "经历表述", "技能呈现", "结构规范"];
    if (!hasEcharts()) {
      var lines = points.map(function (p) {
        return "v" + p.version_no + " " + p.time + " 综合分：" + p.score;
      });
      fallback(el, lines.join("\n"));
      return;
    }
    var labels = [];
    var seen = {};
    points.forEach(function (p) {
      var base = "v" + p.version_no;
      seen[base] = (seen[base] || 0) + 1;
      labels.push(seen[base] > 1 ? base + "#" + seen[base] : base);
    });
    function seriesFor(name, getter, extra) {
      return Object.assign({
        name: name,
        type: "line",
        smooth: true,
        connectNulls: false,
        data: points.map(getter)
      }, extra || {});
    }
    var series = [seriesFor("综合分", function (p) { return p.score; }, { lineStyle: { width: 3 } })];
    names.forEach(function (name) {
      series.push(seriesFor(name, function (p) {
        return p.dimensions && p.dimensions[name] != null ? p.dimensions[name] : null;
      }, { lineStyle: { width: 1.5 } }));
    });
    mount(el, {
      tooltip: {
        trigger: "axis",
        formatter: function (params) {
          if (!params || !params.length) { return ""; }
          var idx = params[0].dataIndex;
          var p = points[idx];
          var text = p.time + "（v" + p.version_no + "，岗位：" + (data.job || "") + "）\n综合分：" + p.score;
          names.forEach(function (n) {
            text += "\n" + n + "：" + (p.dimensions && p.dimensions[n] != null ? p.dimensions[n] : "—");
          });
          return text;
        }
      },
      legend: { data: ["综合分"].concat(names), bottom: 0 },
      grid: { left: 40, right: 24, top: 30, bottom: 60 },
      xAxis: { type: "category", data: labels },
      yAxis: { type: "value", min: 0, max: 100 },
      series: series
    });
  }

  function initMiniTrend(el, data) {
    if (!el || !data) { return; }
    var points = data.points || [];
    if (!points.length) { return; }
    if (!hasEcharts()) {
      fallback(el, points.map(function (p) { return p.label + "：" + p.score; }).join("\n"));
      return;
    }
    mount(el, {
      tooltip: { trigger: "axis" },
      grid: { left: 36, right: 18, top: 20, bottom: 28 },
      xAxis: { type: "category", data: points.map(function (p) { return p.label; }) },
      yAxis: { type: "value", min: 0, max: 100 },
      series: [{ type: "line", smooth: true, data: points.map(function (p) { return p.score; }), areaStyle: { opacity: 0.12 } }]
    });
  }

  function initAdminDaily(el, daily) {
    if (!el) { return; }
    var days = daily || [];
    if (!hasEcharts()) {
      fallback(el, days.map(function (d) { return d.date + "：" + d.count + " 次"; }).join("\n"));
      return;
    }
    mount(el, {
      tooltip: { trigger: "axis" },
      grid: { left: 40, right: 20, top: 24, bottom: 36 },
      xAxis: { type: "category", data: days.map(function (d) { return d.date.slice(5); }) },
      yAxis: { type: "value", minInterval: 1 },
      series: [{ type: "bar", name: "分析量", data: days.map(function (d) { return d.count; }), barMaxWidth: 28 }]
    });
  }

  function initAdminTopJobs(el, topJobs) {
    if (!el) { return; }
    var jobs = topJobs || [];
    if (!hasEcharts()) {
      fallback(el, jobs.length ? jobs.map(function (j) { return j.job + "：" + j.count + " 次"; }).join("\n") : "暂无数据");
      return;
    }
    if (!jobs.length) {
      fallback(el, "暂无数据");
      return;
    }
    mount(el, {
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
      grid: { left: 120, right: 24, top: 20, bottom: 30 },
      xAxis: { type: "value", minInterval: 1 },
      yAxis: { type: "category", data: jobs.map(function (j) { return j.job; }).reverse() },
      series: [{ type: "bar", name: "分析次数", data: jobs.map(function (j) { return j.count; }).reverse(), barMaxWidth: 22 }]
    });
  }

  function resizeAll() {
    chartInstances.forEach(function (chart) {
      try { chart.resize(); } catch (e) { /* ignore */ }
    });
  }
  window.addEventListener("resize", resizeAll);

  document.addEventListener("DOMContentLoaded", function () {
    var radarEl = document.getElementById("result-radar");
    if (radarEl) { initRadar(radarEl, readJson("result-chart-data")); }

    var compareEl = document.getElementById("compare-radar");
    if (compareEl) { initCompareRadar(compareEl, readJson("compare-chart-data")); }

    var trendEl = document.getElementById("trend-chart");
    if (trendEl) { initTrend(trendEl, readJson("trend-data")); }

    var miniEl = document.getElementById("mini-trend-chart");
    if (miniEl) { initMiniTrend(miniEl, readJson("dashboard-data")); }

    var dailyEl = document.getElementById("admin-daily-chart");
    var topEl = document.getElementById("admin-top-jobs-chart");
    if (dailyEl || topEl) {
      var adminData = readJson("admin-dashboard-data") || { days: [], top_jobs: [] };
      if (dailyEl) { initAdminDaily(dailyEl, adminData.days); }
      if (topEl) { initAdminTopJobs(topEl, adminData.top_jobs); }
    }
  });
})();
