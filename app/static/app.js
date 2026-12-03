/* 定格补拍台前端交互：播放器、上传预览、勾选计数、拖拽调序。
   所有核心操作都有 <form> 兜底，JS 只做增强。 */
(function () {
  "use strict";

  /* ---------------- 播放器（订单页与镜头页共用 #shot-player） ---------------- */
  var player = document.getElementById("shot-player");
  if (player) {
    var dataEl = document.getElementById("player-data");
    var frames = [];
    try { frames = JSON.parse(dataEl.textContent || "[]"); } catch (e) { frames = []; }

    var stageImg = document.getElementById("stage-img");
    var stageEmpty = document.getElementById("stage-empty");
    var counter = document.getElementById("stage-counter");
    var nameEl = document.getElementById("stage-name");
    var playBtn = document.getElementById("play-btn");
    var fpsSelect = document.getElementById("fps-select");
    var strip = document.getElementById("player-strip");

    var idx = 0;
    var timer = null;
    var playing = false;

    // 构建播放器内胶片条（服务端也渲染了静态缩略图，这里以 JSON 为准重建一次，
    // 保证链接带版本号且事件统一）
    if (strip && frames.length) {
      strip.innerHTML = "";
      frames.forEach(function (f, i) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "player-thumb" + (i === 0 ? " active" : "");
        b.dataset.index = String(i);
        b.title = "第 " + (i + 1) + " 格 " + (f.name || "");
        var img = document.createElement("img");
        img.src = f.url;
        img.alt = "";
        img.loading = "lazy";
        var num = document.createElement("span");
        num.className = "player-thumb-num";
        num.textContent = String(i + 1);
        b.appendChild(img);
        b.appendChild(num);
        b.addEventListener("click", function () { go(i); pause(); });
        strip.appendChild(b);
      });
    }

    function render() {
      if (!frames.length) {
        if (stageImg) stageImg.removeAttribute("src");
        if (stageEmpty) stageEmpty.hidden = false;
        if (counter) counter.textContent = "0 / 0";
        if (nameEl) nameEl.textContent = "";
        return;
      }
      var f = frames[idx];
      if (stageImg) { stageImg.src = f.url; stageImg.alt = "第 " + (idx + 1) + " 格预览"; }
      if (stageEmpty) stageEmpty.hidden = true;
      if (counter) counter.textContent = (idx + 1) + " / " + frames.length;
      if (nameEl) nameEl.textContent = f.name || "";
      if (strip) {
        var thumbs = strip.querySelectorAll(".player-thumb");
        thumbs.forEach(function (b, i) { b.classList.toggle("active", i === idx); });
        var active = thumbs[idx];
        if (active) active.scrollIntoView({ inline: "center", block: "nearest", behavior: "smooth" });
      }
    }

    function go(i) {
      if (!frames.length) return;
      idx = ((i % frames.length) + frames.length) % frames.length;
      render();
    }

    function stopTimer() { if (timer) { clearInterval(timer); timer = null; } }
    function play() {
      if (!frames.length || playing) return;
      playing = true;
      if (playBtn) playBtn.textContent = "❚❚";
      stopTimer();
      var fps = parseInt(fpsSelect ? fpsSelect.value : "6", 10) || 6;
      timer = setInterval(function () { go(idx + 1); }, Math.max(40, Math.round(1000 / fps)));
    }
    function pause() {
      playing = false;
      if (playBtn) playBtn.textContent = "▶";
      stopTimer();
    }
    function toggle() { playing ? pause() : play(); }

    player.addEventListener("click", function (e) {
      var btn = e.target.closest("[data-act]");
      if (!btn || btn.disabled) return;
      var act = btn.dataset.act;
      if (act === "first") { go(0); pause(); }
      else if (act === "prev") { go(idx - 1); }
      else if (act === "next") { go(idx + 1); }
      else if (act === "last") { go(frames.length - 1); pause(); }
      else if (act === "play") { toggle(); }
    });

    if (fpsSelect) {
      fpsSelect.addEventListener("change", function () { if (playing) { pause(); play(); } });
    }

    document.addEventListener("keydown", function (e) {
      var t = e.target;
      var tag = t && t.tagName ? t.tagName : "";
      if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || (t && t.isContentEditable)) return;
      if (e.code === "Space") {
        // 焦点在按钮上时浏览器会原生触发 click，避免双重切换
        if (tag === "BUTTON") return;
        e.preventDefault();
        toggle();
      } else if (e.code === "ArrowLeft") {
        e.preventDefault(); go(idx - 1);
      } else if (e.code === "ArrowRight") {
        e.preventDefault(); go(idx + 1);
      }
    });

    render();

    // 镜头页管理网格里的缩略图点击 → 联动播放器并暂停在该格
    document.querySelectorAll(".thumb-seek").forEach(function (b) {
      b.addEventListener("click", function () {
        var i = parseInt(b.dataset.seekIndex, 10);
        if (!isNaN(i)) { go(i); pause(); }
        var p = document.getElementById("shot-player");
        if (p && p.scrollIntoView) p.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    });
  }

  /* ---------------- 上传区：选择预览 + 拖拽 ---------------- */
  var pngInput = document.getElementById("png-input");
  if (pngInput) {
    var pickInfo = document.getElementById("upload-pickinfo");
    var uploadSubmit = document.getElementById("upload-submit");
    var uploadHint = document.getElementById("upload-hint");
    var dropzone = document.getElementById("dropzone");
    var uploadForm = document.getElementById("upload-form");

    function isPngFile(f) {
      return f.type === "image/png" || /\.png$/i.test(f.name || "");
    }

    function describe(files) {
      var all = Array.prototype.slice.call(files || []);
      var pngs = all.filter(isPngFile);
      if (!all.length) {
        if (pickInfo) pickInfo.textContent = "";
        if (uploadHint) uploadHint.textContent = "尚未选择文件";
        if (uploadSubmit) uploadSubmit.disabled = true;
        return;
      }
      if (pickInfo) {
        var names = pngs.length ? pngs.map(function (f) { return f.name; }).join("、") : "";
        pickInfo.textContent = "已选 " + pngs.length + " 个 PNG" +
          (all.length !== pngs.length ? "（另有 " + (all.length - pngs.length) + " 个非 PNG 将被服务端拒绝）" : "") +
          (names ? "：" + names : "");
      }
      if (uploadHint) uploadHint.textContent = pngs.length ? "准备上传 " + pngs.length + " 张" : "没有可上传的 PNG";
      if (uploadSubmit) uploadSubmit.disabled = pngs.length === 0;
    }

    pngInput.addEventListener("change", function () { describe(pngInput.files); });

    if (dropzone) {
      ["dragenter", "dragover"].forEach(function (ev) {
        dropzone.addEventListener(ev, function (e) {
          e.preventDefault(); e.stopPropagation();
          dropzone.classList.add("drag");
        });
      });
      ["dragleave", "dragend"].forEach(function (ev) {
        dropzone.addEventListener(ev, function (e) {
          e.preventDefault(); e.stopPropagation();
          dropzone.classList.remove("drag");
        });
      });
      dropzone.addEventListener("drop", function (e) {
        e.preventDefault(); e.stopPropagation();
        dropzone.classList.remove("drag");
        var dt = e.dataTransfer;
        if (dt && dt.files && dt.files.length) {
          try {
            var transfer = new DataTransfer();
            Array.prototype.forEach.call(dt.files, function (f) { transfer.items.add(f); });
            pngInput.files = transfer.files;
          } catch (err) {
            pngInput.files = dt.files;
          }
          describe(pngInput.files);
        }
      });
    }

    if (uploadForm) {
      uploadForm.addEventListener("submit", function (e) {
        if (uploadSubmit && uploadSubmit.disabled) e.preventDefault();
      });
    }
  }

  /* ---------------- 勾选开单：计数 / 全选 / 卡片高亮 ---------------- */
  var checkboxes = Array.prototype.slice.call(document.querySelectorAll(".frame-checkbox"));
  var selectAll = document.getElementById("select-all");
  var countEl = document.getElementById("selected-count");
  var createBtn = document.getElementById("create-order-btn");

  function refreshSelection() {
    var n = checkboxes.filter(function (c) { return c.checked; }).length;
    if (countEl) countEl.textContent = String(n);
    if (createBtn) createBtn.disabled = n === 0;
    checkboxes.forEach(function (c) {
      var card = c.closest(".frame-card");
      if (card) card.classList.toggle("selected", c.checked);
    });
    if (selectAll && checkboxes.length) {
      selectAll.checked = n === checkboxes.length;
      selectAll.indeterminate = n > 0 && n < checkboxes.length;
    }
  }
  checkboxes.forEach(function (c) { c.addEventListener("change", refreshSelection); });
  if (selectAll) {
    selectAll.addEventListener("change", function () {
      checkboxes.forEach(function (c) { c.checked = selectAll.checked; });
      refreshSelection();
    });
  }
  refreshSelection();

  /* ---------------- 画格卡片拖拽调序（局部提交，失败恢复最新格序） ---------------- */
  var strip = document.getElementById("filmstrip");
  if (strip) {
    var dragId = null;

    strip.addEventListener("dragstart", function (e) {
      var card = e.target.closest ? e.target.closest(".frame-card") : null;
      if (!card) return;
      dragId = card.dataset.fid;
      card.classList.add("dragging");
      e.dataTransfer.effectAllowed = "move";
      try { e.dataTransfer.setData("text/plain", dragId || ""); } catch (err) {}
    });

    strip.addEventListener("dragend", function () {
      strip.querySelectorAll(".frame-card.dragging").forEach(function (c) { c.classList.remove("dragging"); });
      dragId = null;
    });

    function cardAfterPointer(x, y) {
      var cards = Array.prototype.slice.call(strip.querySelectorAll(".frame-card:not(.dragging)"));
      var closest = null;
      var best = Infinity;
      cards.forEach(function (card) {
        var box = card.getBoundingClientRect();
        var cx = box.left + box.width / 2;
        var cy = box.top + box.height / 2;
        var dist = Math.hypot(x - cx, y - cy);
        if (dist < best) { best = dist; closest = card; }
      });
      return closest;
    }

    strip.addEventListener("dragover", function (e) {
      if (!strip.querySelector(".frame-card.dragging")) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      var after = cardAfterPointer(e.clientX, e.clientY);
      var dragging = strip.querySelector(".frame-card.dragging");
      if (!dragging) return;
      if (after === null) { strip.appendChild(dragging); }
      else if (after !== dragging.nextElementSibling) { strip.insertBefore(dragging, after); }
    });

    strip.addEventListener("drop", function (e) {
      e.preventDefault();
      var dragging = strip.querySelector(".frame-card.dragging");
      var frameId = dragId || (dragging && dragging.dataset.fid);
      if (!frameId) { window.location.reload(); return; }

      // 只取落点左右两格：拖到首部时 left 留空，拖到尾部时 right 留空。
      // 原地放下也照常提交，由服务端判定 no-op（零 SQL 改写、返回 changed=false）。
      var cards = Array.prototype.slice.call(strip.querySelectorAll(".frame-card"));
      var dropIndex = cards.indexOf(dragging);
      var leftCard = dropIndex > 0 ? cards[dropIndex - 1] : null;
      var rightCard = dropIndex + 1 < cards.length ? cards[dropIndex + 1] : null;
      var payload = {
        frame_id: frameId,
        left_id: leftCard ? leftCard.dataset.fid : null,
        right_id: rightCard ? rightCard.dataset.fid : null
      };

      fetch("/api/frames/move-local", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      }).then(function (resp) {
        if (resp.ok) {
          return resp.json().then(function (result) {
            // 服务端判定 no-op（格号无变化）时本地顺序本就一致，无需刷新。
            if (result.changed) { window.location.reload(); }
          });
        }
        return resp.json().catch(function () { return { error: "调序失败" }; }).then(function (j) {
          var msg = j.error || "调序失败";
          alert("调序冲突未能保存：" + msg + "\n页面将恢复为服务端保存的最新格序，也可以用 ← → 按钮调序。");
          window.location.reload();
        });
      }).catch(function () {
        alert("网络异常，调序未能保存。\n页面将刷新恢复服务端顺序，也可以用 ← → 按钮调序。");
        window.location.reload();
      });
    });
  }
})();
