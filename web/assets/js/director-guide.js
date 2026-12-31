/* The simple desk is one actual meeting task, not a second broadcast engine.
 * It reuses stage controls and the confirmed rundown transaction of the full desk. */
(() => {
  'use strict';
  if(!guidedEntry)return;
  /* 直播预览改为状态驱动只读投影：按需加载独立模块，避免把第二份舞台页嵌进编导台。 */
  (()=>{
    if(window.KunyuDirectorMirror)return;
    try{
      const script=document.createElement('script');
      script.src='assets/js/director-mirror.js?v=20261231-mirror-pages-frames';
      script.async=false;script.dataset.directorMirror='1';
      script.onload=()=>{try{window.KunyuDirectorGuide?.sync?.()}catch(_){}};
      document.head.appendChild(script);
    }catch(_){/* 脚本被阻断时只保留状态标签，不抛错 */}
  })();
  /* v6 纸面演播室：无显式主题偏好时沿用原型的纸面浅色，顶栏可一键切控制室深色。 */
  const preferPaperTheme=()=>{try{const tp=new URLSearchParams(location.search);if(tp.get('theme')||localStorage.getItem('kunyu_theme'))return;
    if(window.KunyuTheme?.apply)window.KunyuTheme.apply('light',{silent:true});else document.documentElement.setAttribute('data-theme','light');}catch(_){}};
  document.addEventListener('DOMContentLoaded',()=>setTimeout(preferPaperTheme,0));
  window.addEventListener('load',()=>setTimeout(preferPaperTheme,0));
  const fullNav=document.querySelector('.rail');
  const desk=document.createElement('section');
  desk.id='directorGuide';
  desk.setAttribute('aria-label','会议进行台');
  desk.innerHTML=
    '<div class="dg-shell" id="dgShell">'+
      '<aside class="dg-sidebar" aria-label="工作区导航"><div class="dg-sb-inner">'+
        '<div class="dg-sb-head"><div class="dg-brand"><div class="dg-brand-mark" aria-hidden="true">鲲</div><div class="dg-brand-text"><span class="dg-brand-title">编导台</span><span class="dg-brand-sub">神州鲲泰 · 播控工作区</span></div></div>'+
          '<button type="button" class="dg-icon-btn dg-sb-toggle" id="dgSidebarToggle" title="收起侧栏" aria-label="收起侧栏"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M11 17l-5-5 5-5M18 17l-5-5 5-5"/></svg></button></div>'+
        '<nav class="dg-sb-nav" aria-label="工作区导航">'+
          '<button type="button" class="dg-sb-nav-item is-active" data-dg-nav="stage" aria-current="page"><span class="dg-sb-nav-left"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/></svg><span>播控台</span></span></button>'+
          '<button type="button" class="dg-sb-nav-item" data-dg-nav="docs"><span class="dg-sb-nav-left"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M8 12h8m-8 3h5"/></svg><span>资料和文档</span></span></button>'+
        '</nav>'+
        '<div class="dg-sb-divider"></div>'+
        '<aside class="dg-rundown" aria-label="会议环节"><h2 class="dg-rundown-title"><span>节目环节</span><span id="guideRundownTotal"></span></h2><ol id="guideRundown" class="dg-rundown-list"></ol></aside>'+
        '<details class="dg-sb-ops" id="dgSbOps"><summary class="dg-sb-ops-head"><span>运维与预检</span><span class="dg-sb-ops-dot" id="dgSbOpsDot" hidden></span></summary><div class="dg-sb-ops-list">'+
          '<button type="button" class="dg-sb-nav-item" data-dg-nav="diag"><span class="dg-sb-nav-left"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg><span>系统诊断</span></span><span class="dg-sb-nav-badge" id="dgNavDiagBadge" hidden></span></button>'+
          '<button type="button" class="dg-sb-nav-item" data-dg-nav="logs"><span class="dg-sb-nav-left"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65"><path d="M4 6h16M4 12h16M4 18h10"/></svg><span>事件日志</span></span><span class="dg-sb-nav-badge" id="dgNavLogBadge" hidden></span></button>'+
          '<button type="button" class="dg-sb-nav-item" data-dg-nav="preflight"><span class="dg-sb-nav-left"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg><span>上线预检</span></span><span class="dg-sb-nav-badge" id="dgNavPfBadge" hidden></span></button>'+
        '</div></details>'+
      '</div></aside>'+
      '<div class="dg-workspace">'+
        '<header class="dg-head" id="dgTopbar"><div class="dg-tb-left"><button type="button" class="dg-icon-btn dg-expand-sb" id="dgExpandSb" title="展开侧栏" aria-label="展开侧栏"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M13 17l5-5-5-5M6 17l5-5-5-5"/></svg></button><div class="dg-breadcrumb"><span>编导台</span><span class="sep">/</span><strong id="dgCrumb"></strong></div>'+
          '<div class="dg-status"><strong id="guideMode"></strong><span id="guidePlan"></span><span id="guideStage" hidden></span></div></div>'+
          '<div class="dg-head-tools"><button type="button" id="guideStageLink" hidden>直播大屏</button><button type="button" id="guideCaptions" aria-pressed="true" title="点击关闭字幕">字幕 开</button><button type="button" id="guideInterrupt" disabled><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M9 6v12M15 6v12"/></svg><span>打断播报</span></button></div>'+
          '<span class="dg-head-sep" aria-hidden="true"></span>'+
          '<div class="dg-head-utils"><span class="dg-clock tabular" id="dgClock">--:--:--</span>'+
            '<button type="button" class="dg-icon-btn dg-theme-btn" id="dgThemeBtn" title="切换浅色 / 控制室深色" aria-label="切换主题"><svg class="dg-ico-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z"/></svg><svg class="dg-ico-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg></button></div>'+
          '<div class="dg-tb-right"><div class="dg-footer"><button type="button" id="guideNext" class="primary"><span class="dg-next-label"></span></button>'+
              '<a id="guideHome" class="secondary" href="./index.html" hidden>返回主页</a>'+
              '<a id="guideMinutes" class="primary" hidden>查看本场纪要</a></div></div></header>'+
        '<main class="dg-canvas">'+
          '<div class="dg-mode-note dg-footer-caption" id="dgModeNote"><div class="dg-mode-note-left"><span class="dg-mode-note-dot" aria-hidden="true"></span><div class="dg-mode-note-text"><p id="guideNextHint" class="dg-next-hint" hidden></p><p id="guideStatus" role="status"></p></div></div><button id="guideOpeningSkip" type="button" hidden>跳过试听</button></div>'+
          '<div id="guideRenderWarning" class="dg-render-warning" role="alert" hidden><strong id="guideRenderTitle"></strong><span id="guideRenderDetail"></span></div>'+
          '<div id="guideSpeechWarning" class="dg-speech-warning" role="alert" hidden><strong id="guideSpeechTitle"></strong><div class="dg-speech-copy"><span id="guideSpeechDetail"></span></div><div class="dg-speech-actions"><button type="button" id="guideSpeechRetry">重试本句</button><button type="button" id="guideSpeechContinue" hidden>仍要继续下一项</button><button type="button" id="guideSpeechDiag">检查语音服务</button></div></div>'+
          '<div class="dg-card"><div class="dg-panes"><div class="dg-content"><div class="dg-hero"><div class="dg-hero-top"><button type="button" id="guidePosition" class="dg-position" aria-haspopup="dialog" aria-controls="guideAgendaDialog"></button><div class="dg-hero-actions"><button type="button" id="guideCueEdit" hidden>修改</button><button type="button" id="guideEndLive" class="dg-end-live-btn" hidden>结束会议</button><button type="button" id="guideMore" aria-label="更多操作" title="更多操作" aria-expanded="false">⋯</button></div></div><div class="dg-title-row"><h1 tabindex="-1" id="guideTitle" aria-live="polite"></h1><span id="guideEndBadge" class="dg-end-badge" hidden title="演练场次，不计入正式会议">演练</span></div><p id="guideOwner" hidden></p><p id="guideTiming" class="dg-timing" hidden></p></div>'+
      '<div class="tl" id="guideTimeline" aria-label="全场进度" hidden></div>'+
      '<section id="guideEndSummary" class="dg-end-summary" aria-label="会后摘要" hidden>'+
        '<div class="dg-end-top"><div class="dg-end-name-wrap"><span class="dg-end-kicker">会议名称</span><strong id="guideEndName"></strong></div>'+
          '<p id="guideEndState" class="dg-end-state" role="status"><span class="dg-end-dot" aria-hidden="true"></span><span id="guideEndStateText"></span></p></div>'+
        '<dl class="dg-end-facts">'+
          '<div class="dg-end-fact" id="guideEndRangeWrap"><dt>时间</dt><dd id="guideEndRange"></dd></div>'+
          '<div class="dg-end-fact" id="guideEndDurationWrap"><dt>总时长</dt><dd id="guideEndDuration"></dd></div>'+
          '<div class="dg-end-fact" id="guideEndAgendaWrap"><dt>议程</dt><dd id="guideEndAgenda"></dd></div>'+
        '</dl>'+
        '<div id="guideEndActions" class="dg-end-actions" hidden><button type="button" id="guideNewMeeting" class="primary" hidden>准备下一场</button><button type="button" id="guideCopyMinutes" hidden>复制纪要链接</button></div>'+
      '</section>'+
      '<div class="dg-main"><div class="dg-stage"><div id="guideDevice" hidden><div id="guideDeviceTools"><span>本页播放</span></div><div id="guideDeviceView"></div></div><div id="guideSurface" hidden><span id="guideSurfaceTag" hidden>计划画面</span><span id="guideFallback"></span><img id="guideArt" alt="" hidden>'+
          '<div id="guideDeckPager" hidden><button type="button" id="guideDeckPrev" aria-label="上一页">‹</button><span id="guideDeckPage" aria-live="polite"></span><button type="button" id="guideDeckNext" aria-label="下一页">›</button></div>'+
          '<div class="kt-title-card" id="guideCard" hidden><b></b></div><div id="agendaProgrammeStage"></div><button id="guideImageRetry" type="button" hidden>重试加载画面</button>'+
          '<button type="button" id="guideEnlarge" aria-label="放大查看计划画面" title="放大查看计划画面" aria-pressed="false"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M9 4H4v5m11-5h5v5M9 20H4v-5m11 5h5v-5"/></svg></button></div>'+
        '<div class="dg-safe-frame" aria-hidden="true"><i></i><i></i><i></i><i></i></div><span class="dg-stage-tally" id="dgStageTally" aria-hidden="true"></span></div>'+
        '<div class="dg-copy"><div class="dg-script-header"><span id="guideScriptTitle"></span><span id="guideVoiceState" role="status"></span><span id="guideScriptNotice" role="status"></span>'+
          '<button type="button" id="guideAudioOnly" hidden>仅听台词</button><button type="button" id="guideSkip" hidden>跳过试听</button><button type="button" id="guideReplay" hidden>重听</button></div>'+
        '<div class="dg-script-wrap"><p id="guideScript" tabindex="0"></p><div id="guideScriptFade" class="dg-script-fade" aria-hidden="true" hidden><span>继续向下滑动查看全文</span></div></div><div class="dg-next-preview" id="dgNextPreview" hidden><div class="dg-next-preview-head"><span class="dg-next-kicker">下一项预告</span><span class="dg-next-dur tabular" id="dgNextPreviewDur"></span></div><div class="dg-next-preview-title" id="dgNextPreviewTitle"></div><p class="dg-next-preview-line" id="dgNextPreviewLine"></p><div class="dg-next-preview-foot"><span class="dg-next-preview-state" id="dgNextPreviewState"></span><button type="button" id="dgNextPreviewBtn" class="dg-dock-btn dg-next-preview-btn" hidden>切到下一项 →</button></div></div><p id="guideCaption" hidden></p></div></div>'+
        '<div class="dg-props" id="dgProps" role="group" aria-label="导播控制坞">'+
          '<div class="dg-dock-outputs">'+
            '<button type="button" class="dg-prop is-on" data-dg-output="舞台声音" aria-pressed="true" title="开关观众大屏声音"><svg class="dg-prop-ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 9h4l5-4v14l-5-4H3z M15 9q3 3 0 6 M18 6q6 6 0 12"/><path class="off-mark" d="m3 3 18 18"/></svg><span>声音</span></button>'+
            '<button type="button" class="dg-prop is-on" data-dg-output="舞台大屏" aria-pressed="true" title="切换正常出画或黑屏安全垫片（不关闭大屏页面）"><svg class="dg-prop-ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M2.5 4.5h19v13h-19z M12 18v3m-5 0h10"/><path class="off-mark" d="m3 3 18 18"/></svg><span>大屏</span></button>'+
            '<button type="button" class="dg-prop" data-dg-output="录制" aria-pressed="false" title="开关本地录制"><svg class="dg-prop-ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0"/><path class="off-mark" d="m3 3 18 18"/></svg><span>录制</span></button>'+
            '<span class="dg-props-sep" aria-hidden="true"></span>'+
            '<span class="dg-props-label" id="dgCaptionLabel"><svg class="dg-prop-ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 5h18v14H3z M6 11h4m-4 3h3m3-3h5m-5 3h6"/><path class="off-mark" d="m3 3 18 18"/></svg><span>字幕</span></span>'+
            '<div class="seg dg-scope-seg" id="dgSubScope" role="group" aria-label="字幕显示范围">'+
              '<button type="button" class="seg-btn active" data-dg-scope="all">全部</button>'+
              '<button type="button" class="seg-btn" data-dg-scope="host_only">仅主持</button>'+
              '<button type="button" class="seg-btn" data-dg-scope="off">关闭</button>'+
            '</div>'+
          '</div>'+
          '<div class="dg-dock-actions" id="dgDockActions">'+
            '<button type="button" id="dgDockGraphic" class="dg-dock-btn">推送资料…</button>'+
          '</div>'+
        '</div>'+
        '<div class="dg-graphic-bar" id="dgGraphicBar" role="group" aria-label="资料播出快捷控制">'+
          '<div class="dg-graphic-info">'+
            '<span class="dg-graphic-dot" id="dgGraphicDot" aria-hidden="true" hidden></span>'+
            '<span class="dg-graphic-label" id="dgGraphicLabel">当前无资料上屏</span>'+
            '<span class="dg-graphic-page tabular" id="dgGraphicPage" hidden></span>'+
          '</div>'+
          '<div class="dg-graphic-actions">'+
            '<button type="button" id="dgGraphicPrev" class="dg-dock-btn" aria-label="资料上一页" hidden>上一页</button>'+
            '<button type="button" id="dgGraphicNext" class="dg-dock-btn" aria-label="资料下一页" hidden>下一页</button>'+
            '<button type="button" id="dgGraphicClear" class="dg-dock-btn" hidden>撤下</button>'+
            '<button type="button" id="dgGraphicDrawer" class="dg-dock-btn">快选资料…</button>'+'<button type="button" id="dgGraphicOpen" class="dg-dock-btn">推送资料…</button>'+
          '</div>'+
        '</div>'+
        '<div id="guideFollowing"><span>下一项</span><strong id="guideFollowingName"></strong></div>'+
        '<details id="guideDetails"><summary id="guideDetailTitle">更多操作</summary><p id="guideFullTitle" hidden></p><p id="guideMaterial" hidden></p>'+
          '<div class="dg-listen"><button type="button" id="guideAudio">试听样音</button><span role="status" id="guideAudioState"></span></div>'+
          '<div class="dg-detail-actions"><button type="button" id="guideRemote" hidden>另开投屏窗口</button><button type="button" id="guideBack">预览上一项</button>'+
          '<button type="button" id="guideRehearse">返回编辑</button><button type="button" id="guideEdit">编辑节目单</button><button type="button" id="guideRetrySync" hidden>重试同步</button><button type="button" id="guideReviewSync" hidden>核对新版本</button>'+
          '<button type="button" id="guideFinish">准备开会</button><span id="guideModeTools" hidden><button type="button" id="guideAdvanced" hidden><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M19 12H5m7-7-7 7 7 7"/></svg><span id="guideAdvancedText">打开完整编导台</span></button></span></div>'+
       '</details></div></div></div>'+
        '<section class="dg-page" id="dgDocsView" hidden aria-label="资料和文档">'+
          '<div class="dg-page-head"><div class="doc-kicker-row"><span class="doc-kicker">文档管理 · 上传 / 查看 / 编辑 / 删除</span></div><h1 class="doc-title">资料和文档</h1><p class="doc-meta">统一管理演示文稿，无需关联节目单；上传后点击即可在右侧查看。</p></div>'+
          '<div class="dg-docs-mount" id="dgDocsMount"></div>'+
        '</section>'+
        '<section class="dg-page" id="dgDiagView" hidden aria-label="系统与算力诊断">'+
          '<div class="dg-page-head dg-diag-head"><div class="dg-diag-head-copy"><div class="doc-kicker-row"><span class="doc-kicker tabular" id="dgDiagKicker">实时状态 · 硬件遥测</span></div><h1 class="doc-title">系统与算力诊断</h1><p class="doc-meta" id="dgDiagMeta">只看异常：正在读取链路与显存水位…</p></div><button type="button" class="btn dg-diag-refresh" id="dgDiagRefresh">刷新采样</button></div>'+
          '<div class="diag-kpi-strip" id="dgDiagKpis">'+
            '<div class="kpi-card" data-dg-kpi="cpu"><div><div class="kpi-label">主机 CPU</div><div class="kpi-val tabular" id="dgKpiCpu">—</div><div class="kpi-bar-track" data-kpi-bar="cpu"><i class="kpi-bar-fill" data-kpi-fill="cpu"></i></div></div><svg class="kpi-spark" viewBox="0 0 68 26" fill="none" aria-hidden="true"><path data-spark="cpu" d="M2 20 L14 17 L26 19 L38 11 L50 14 L66 10" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/><circle data-spark-dot="cpu" cx="66" cy="10" r="2.1" fill="currentColor"/></svg></div>'+
            '<div class="kpi-card" data-dg-kpi="memory"><div><div class="kpi-label">系统内存</div><div class="kpi-val tabular" id="dgKpiMemory">—</div><div class="kpi-bar-track" data-kpi-bar="memory"><i class="kpi-bar-fill" data-kpi-fill="memory"></i></div></div><svg class="kpi-spark" viewBox="0 0 68 26" fill="none" aria-hidden="true"><path data-spark="memory" d="M2 16 L16 14 L30 14 L44 12 L56 13 L66 11" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/><circle data-spark-dot="memory" cx="66" cy="11" r="2.1" fill="currentColor"/></svg></div>'+
            '<div class="kpi-card" data-dg-kpi="disk" id="dgDiskKpi"><div><div class="kpi-label">系统磁盘</div><div class="kpi-val tabular" id="dgKpiDisk">—</div><div class="kpi-bar-track" data-kpi-bar="disk"><i class="kpi-bar-fill" data-kpi-fill="disk"></i></div></div><svg class="kpi-spark" viewBox="0 0 68 26" fill="none" aria-hidden="true"><path data-spark="disk" d="M2 20 L16 17 L30 14 L44 10 L56 7 L66 4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/><circle data-spark-dot="disk" cx="66" cy="4" r="2.1" fill="currentColor"/></svg></div>'+
          '</div>'+
          '<div class="diag-grid"><div class="diag-side">'+
            '<div><div class="sub-head"><span>服务链路</span><span class="tabular" id="dgSvcMeta">—</span></div><div class="svc-list" id="dgSvcList"></div></div>'+
            '<div><div class="sub-head"><span>观看链路</span><span class="tabular" id="dgVideoMeta">—</span></div><div class="svc-list" id="dgVideoList"></div></div>'+
          '</div><div class="npu-matrix-wrap"><div class="sub-head"><span id="dgNpuTitle">NPU 算力</span><span id="dgNpuMeta"></span></div><div class="npu-grid" id="dgNpuGrid"></div><div class="npu-detail" id="dgNpuDetail">等待设备读数…</div></div></div>'+
          '<h3 class="diag-section-title">本机编导状态</h3>'+
          '<div class="kpis" id="dgLocalKpis">'+
            '<div class="kpi"><div class="kpi-label">舞台连接</div><div class="kpi-value" id="dgKpiStage">—</div><div class="kpi-sub" id="dgKpiStageSub">等待状态</div></div>'+
            '<div class="kpi"><div class="kpi-label">画面回传</div><div class="kpi-value" id="dgKpiFrame">—</div><div class="kpi-sub" id="dgKpiFrameSub">等待状态</div></div>'+
            '<div class="kpi"><div class="kpi-label">节目版本</div><div class="kpi-value tabular" id="dgKpiRev">—</div><div class="kpi-sub">每次上屏递增</div></div>'+
            '<div class="kpi"><div class="kpi-label">最近画面</div><div class="kpi-value tabular" id="dgKpiAge">—</div><div class="kpi-sub">每秒刷新</div></div>'+
          '</div>'+
          '<div class="diag-cols"><section class="dg-subcard"><div class="ncs-head"><strong>当前议程</strong><span id="dgAgendaMeta"></span></div><ol class="diag-agenda" id="dgDiagAgenda"></ol></section>'+
            '<div class="diag-side">'+
              '<section class="dg-subcard"><div class="ncs-head"><strong>播出状态</strong><span id="dgOutMeta">—</span></div><div class="diag-chips" id="dgOutChips"></div><p class="ncs-desc" id="dgOutDesc"></p></section>'+
              '<section class="dg-subcard"><div class="ncs-head"><strong>数字人播报</strong><span id="dgSpeechMeta">自动待命</span></div><div class="diag-speech" id="dgSpeechBody"><strong>尚未播报</strong><p>发送播报或手动播放后，这里显示原文。</p></div></section>'+
            '</div></div>'+
          '<h3 class="diag-section-title">工具</h3>'+
          '<div class="dg-tools-grid">'+
            '<section class="dg-subcard"><div class="ncs-head"><strong>访问令牌</strong><span>本机保存</span></div><label class="dg-field" for="dgActorName">编导名称</label><input class="d-input" id="dgActorName" maxlength="32" autocomplete="nickname" placeholder="编导名称（默认自动生成）"/><input class="d-input" id="dgTokenInput" type="password" autocomplete="off" placeholder="未设置（服务端也未启用令牌）"/><div class="ncs-actions"><button type="button" class="btn btn-outline btn-sm" id="dgTokenSave">保存并重载</button></div><small class="ncs-hint">服务端启用 KUNYU_CONTROL_TOKEN 时才需要填写；留空保存即清除。</small></section>'+
            '<section class="dg-subcard"><div class="ncs-head"><strong>呈现基线</strong><span id="dgBaseMeta">读取中…</span></div><p class="ncs-desc" id="dgBaseText">正在读取形象与音色…</p><div class="ncs-actions"><button type="button" class="btn btn-outline btn-sm" id="dgBaseRestore">一键调音</button></div></section>'+
            '<section class="dg-subcard"><div class="ncs-head"><strong>操作速查</strong><span>本页</span></div><p class="ncs-desc">接管 → 应用到待播 → 确认上屏；Alt+T 上屏，Alt+B 回切；安全静音要长按 0.9 秒，再点一次恢复；结束会议后纪要在下方「会议纪要」。</p></section>'+
            '<section class="dg-subcard"><div class="ncs-head"><strong>会议纪要</strong><span id="dgMinutesMeta">读取中…</span></div><div class="ncs-desc" id="dgMinutesBody">正在读取纪要…</div></section>'+
            '<section class="dg-subcard"><div class="ncs-head"><strong>会议主持</strong><span id="dgMeetMeta">读取中…</span></div><p class="ncs-desc" id="dgMeetBody">正在读取会议状态…</p><div class="ncs-actions"><button type="button" class="btn btn-outline btn-sm" id="dgMeetBack">回到会议议程</button><button type="button" class="btn btn-red-outline btn-sm" id="dgMeetEnd" hidden>结束会议</button><a class="btn btn-outline btn-sm" href="/host.html" target="_blank" rel="noopener">打开会议主持 ↗</a></div></section>'+
          '</div>'+
        '</section>'+
        '<section class="dg-page" id="dgLogsView" hidden aria-label="事件日志">'+
          '<div class="dg-page-head"><div class="doc-kicker-row"><span class="doc-kicker">播控审计 · 最近操作</span><span class="doc-meta-inline" id="dgLogsMeta"></span></div><h1 class="doc-title">事件日志</h1></div>'+
          '<div class="log-toolbar"><div class="log-toolbar-left"><div class="seg" id="dgLogSeg" role="group" aria-label="日志筛选"><button type="button" class="seg-btn active" data-dg-log-filter="all">全部</button><button type="button" class="seg-btn" data-dg-log-filter="ctrl">播控</button><button type="button" class="seg-btn" data-dg-log-filter="warn">降级</button><button type="button" class="seg-btn" data-dg-log-filter="err">告警</button></div><input type="text" class="log-search" id="dgLogSearch" placeholder="搜事件、来源或时间"/></div></div>'+
          '<div class="log-card"><div class="log-table-head"><span>时间</span><span>类别</span><span class="col-actor">来源</span><span>详情</span></div><div class="log-scroll" id="dgLogRows"></div><div class="log-footer"><span class="tabular" id="dgLogFoot"></span><span>每 5 秒刷新</span></div></div>'+
        '</section>'+
        '<section class="dg-page" id="dgPreflightView" hidden aria-label="上线预检">'+
          '<div class="dg-page-head"><div class="doc-kicker-row"><span class="doc-kicker">上线前检查 · 单一可信结论</span><button type="button" class="btn btn-outline btn-sm" id="dgPfRefresh">重新检查</button></div><h1 class="doc-title">上线预检</h1></div>'+
          '<div class="pf-hero"><div class="pf-ring-wrap"><svg class="pf-ring" viewBox="0 0 64 64" aria-hidden="true"><circle class="track" cx="32" cy="32" r="26"/><circle class="prog" id="dgPfRing" cx="32" cy="32" r="26" stroke-dasharray="163.36" stroke-dashoffset="163.36"/></svg><span class="pf-ring-pct tabular" id="dgPfPct">—</span></div>'+
            '<div class="pf-hero-copy"><div class="pf-hero-heading" id="dgPfHeading">读取中…</div><div class="pf-hero-desc" id="dgPfDesc"></div></div>'+
            '<div class="pf-hero-actions"><button type="button" class="btn btn-ink btn-sm" id="dgPfRetryAll" hidden>全部重试</button><button type="button" class="btn btn-outline btn-sm" id="dgPfCopy">复制诊断清单</button></div></div>'+
          '<div class="check-list" id="dgPfList"></div>'+
        '</section>'+
        '</main>'+
      '</div>'+
    '</div>'+
    '<div class="dg-drawer-backdrop" id="dgDocsDrawerBackdrop" hidden></div><aside class="dg-docs-drawer" id="dgQuickDocsDrawer" role="dialog" aria-modal="false" aria-labelledby="dgDocsDrawerTitle" hidden><div class="dg-drawer-head"><h2 class="dg-drawer-title" id="dgDocsDrawerTitle">资料播出</h2><div class="dg-drawer-tabs" role="tablist" aria-label="推送类型"><button type="button" class="dg-drawer-tab is-active" data-dg-drawer-tab="decks" role="tab" aria-selected="true">文稿</button><button type="button" class="dg-drawer-tab" data-dg-drawer-tab="text" role="tab" aria-selected="false">投字</button></div><span class="dg-drawer-sync-dot" id="dgDrawerLiveDot" hidden title="当前有资料正在播出"></span><button type="button" class="dg-drawer-close" id="dgDrawerClose" aria-label="关闭资料抽屉">×</button></div><div class="dg-drawer-now" id="dgDrawerNow"><div class="dg-drawer-now-info"><span id="dgDrawerNowLabel">当前无资料上屏</span><span class="dg-drawer-now-page tabular" id="dgDrawerNowPage" hidden></span><span class="dg-drawer-keyhint" id="dgDrawerKeyHint" hidden>← / → 翻页</span></div><div class="dg-drawer-now-actions"><button type="button" class="dg-dock-btn" id="dgDrawerTakeControl" hidden>接管播控</button><button type="button" class="dg-dock-btn" id="dgDrawerPrev" hidden>上一页</button><button type="button" class="dg-dock-btn" id="dgDrawerNext" hidden>下一页</button><button type="button" class="dg-dock-btn" id="dgDrawerClear" hidden>撤下</button></div></div><div class="dg-drawer-pane" id="dgDrawerDecksPane"><div class="dg-drawer-search-wrap"><input type="search" id="dgDrawerSearch" class="dg-drawer-search" placeholder="筛选本场文稿标题…" autocomplete="off"/></div><div class="dg-drawer-body" id="dgDrawerList"><div class="dg-drawer-empty">正在读取文稿列表…</div></div></div><div class="dg-drawer-pane" id="dgDrawerTextPane" hidden><div class="dg-drawer-text-wrap"><textarea id="dgDrawerTextInput" class="dg-drawer-textarea" rows="6" maxlength="6000" placeholder="输入要立即投上大屏的提示、金句或说明…"></textarea><div class="dg-drawer-text-foot"><span class="dg-drawer-text-count tabular" id="dgDrawerTextCount">0 / 6000</span><div class="dg-drawer-text-actions"><button type="button" class="dg-dock-btn" id="dgDrawerTextClearInput">清空</button><button type="button" class="dg-dock-btn is-primary" id="dgDrawerTextPush" disabled>直接上屏</button></div></div><p class="dg-drawer-text-tip">侧栏展示，不影响数字人口型；支持多页自动切分。</p></div></div><div class="dg-drawer-foot"><span class="dg-drawer-status" id="dgDrawerStatus" role="status"></span><button type="button" class="dg-dock-btn" id="dgDrawerManageAll">管理全部资料…</button></div></aside>'+
    '<dialog id="guideNextDialog" class="guide-next-dialog" aria-labelledby="guideNextTitle">'+
      '<h2 id="guideNextTitle">下一步</h2>'+
      '<p class="guide-next-hint">确认后将立即切换观众画面并播报；可先修改本环节台词。</p>'+
      '<textarea id="guideNextInput" rows="5" aria-label="下一环节台词"></textarea>'+
      '<div class="guide-next-ai"><span class="guide-next-ai-label">AI 改写</span>'+
      '<div id="guideNextAiStyles" role="group" aria-label="改写方式"></div></div>'+
      '<p id="guideNextAiStatus" class="guide-next-ai-status" role="status"></p>'+
      '<p id="guideNextStatus" class="guide-next-status" role="status"></p>'+
      '<div class="guide-next-actions"><button type="button" id="guideNextCancel">取消</button>'+
      '<button type="button" id="guideNextConfirm" class="primary">确认并播报</button></div>'+
    '</dialog>'+
    '<dialog id="guideEditDialog" class="guide-next-dialog" aria-labelledby="guideEditTitle">'+
      '<h2 id="guideEditTitle">改台词</h2>'+
      '<p id="guideEditHint" class="guide-next-hint">只修改当前环节台词，保存到本场节目单；不会自动播报或重播。</p>'+
      '<textarea id="guideEditInput" rows="5" maxlength="4000" aria-label="当前环节台词"></textarea>'+
      '<p id="guideEditStatus" class="guide-next-status" role="status"></p>'+
      '<div class="guide-next-actions"><button type="button" id="guideEditCancel">取消</button>'+
      '<button type="button" id="guideEditConfirm" class="primary">保存台词</button></div>'+
    '</dialog>'+
    '<dialog id="guideInterruptDialog" class="guide-next-dialog" aria-labelledby="guideInterruptTitle">'+
      '<h2 id="guideInterruptTitle">打断播报</h2>'+
      '<p id="guideInterruptHint" class="guide-next-hint">当前没有播报：可直接发送台词，或先用 AI 生成候选。</p>'+
      '<div class="guide-interrupt-presets" id="guideInterruptPresets" role="group" aria-label="预设打断台词">'+
        '<button type="button" data-interrupt-preset="打断一下，这里需要补充说明。">打断一下，这里需要补充说明。</button>'+
        '<button type="button" data-interrupt-preset="请稍等，我先确认一下。">请稍等，我先确认一下。</button>'+
        '<button type="button" data-interrupt-preset="先暂停一下，我们调整后继续。">先暂停一下，我们调整后继续。</button>'+
        '<button type="button" data-interrupt-preset="不好意思打断，接下来由我补充。">不好意思打断，接下来由我补充。</button></div>'+
      '<div class="guide-interrupt-ai"><button type="button" id="guideInterruptAi">AI 生成打断台词</button></div>'+
      '<div class="guide-interrupt-ai-candidates" id="guideInterruptAiCandidates" role="group" aria-label="AI 生成候选" hidden></div>'+
      '<p id="guideInterruptAiStatus" class="guide-next-ai-status" role="status"></p>'+
      '<textarea id="guideInterruptInput" rows="4" maxlength="400" aria-label="要播报的台词" placeholder="输入或选择要立即播报的台词"></textarea>'+
      '<p id="guideInterruptStatus" class="guide-next-status" role="status"></p>'+
      '<div class="guide-next-actions"><button type="button" id="guideInterruptCancel">取消</button>'+
      '<button type="button" id="guideInterruptDirect" hidden>直接打断</button>'+
      '<button type="button" id="guideInterruptConfirm" class="primary">立即播报</button></div>'+
    '</dialog>'+
    '<dialog id="guideStageDialog" class="guide-next-dialog" aria-labelledby="guideStageTitle">'+
      '<h2 id="guideStageTitle">直播大屏还没打开</h2>'+
      '<p class="guide-next-hint">打开一次直播大屏（可放到观众投影或副屏），之后在编导台直接点「开始会议」即可，无需反复切屏。</p>'+
      '<div class="guide-next-actions"><button type="button" id="guideStageCancel">取消</button>'+
      '<button type="button" id="guideStageOpen" class="primary">打开直播大屏</button></div>'+
    '</dialog>'+
    '<dialog id="guideAgendaDialog" class="guide-next-dialog" aria-labelledby="guideAgendaTitle">'+
      '<h2 id="guideAgendaTitle">会议议程</h2>'+
      '<p id="guideAgendaHint" class="guide-next-hint">选择要预览的环节，不会切换观众画面。</p>'+
      '<ol id="guideAgendaList" class="dg-agenda-list"></ol>'+
      '<div class="guide-next-actions"><button type="button" id="guideAgendaClose">关闭</button></div>'+
    '</dialog>';
  $('studioHead').before(desk);
  const interruptDialog=$('guideInterruptDialog'),interruptInput=$('guideInterruptInput'),
    interruptStatus=$('guideInterruptStatus');
  const interruptDefaultLine='打断一下，这里需要补充说明。';
  let interruptBusy=false,interruptBusySeq=0,interruptAiController=null,interruptAiToken=0,interruptRefreshToken=0;
  let interruptOpened=null,interruptActionToken=0;
  let cueEditDialog=null,cueEditTarget=null,cueEditToken=0,cueEditBusy=false;
  const stageDialog=$('guideStageDialog');
  function closeStageDialog(){if(stageDialog?.open)stageDialog.close();}
  function openStageDialog(){
    if(!stageDialog)return;
    if(!stageDialog.open)stageDialog.showModal();
    try{$('guideStageCancel')?.focus({preventScroll:true});}catch(_){}
  }
  $('guideStageCancel').onclick=closeStageDialog;
  $('guideStageOpen').onclick=event=>{closeStageDialog();openAudienceFullscreen(event);};
  stageDialog?.addEventListener('cancel',event=>{event.preventDefault();closeStageDialog();});
  function closeInterrupt(){if(interruptDialog?.open)interruptDialog.close();}
  const show=(id,value)=>{const el=$(id);if(el.hidden===!!value)el.hidden=!value;};
  function text(id,value){const node=$(id);if(node.textContent!==value)node.textContent=value;}
  // #924：渲染服务不可达/仅语音兜底时，编导台不能继续宣称“观众画面已确认/
  // 已上屏”。只认服务端 show state 的 render 降级字段，不把 TTS/ASR 故障混进来。
  function renderDegraded(s){
    const r=s&&typeof s.render==='object'?s.render:null;
    if(!r)return null;
    const degraded=r.degraded===true||r.audio_only===true||!!r.error;
    if(!degraded)return null;
    return {audioOnly:r.audio_only===true,error:String(r.error||'').trim()};
  }
  function renderDegradedCopy(issue){
    if(!issue)return {title:'',detail:''};
    const short=issue.error&&issue.error.length>90?issue.error.slice(0,87)+'…':issue.error;
    return {
      title:issue.audioOnly?'人物画面已降级为仅语音':'渲染服务不可用，人物画面不可用',
      detail:(short?'原因：'+short+'。':'')+'请检查渲染服务后重试；如继续，将只有声音，观众看不到数字人画面。'
    };
  }
  // #922：TTS/音色服务不可达是依赖故障，不能误报成“主持设置音色不对”。
  const TTS_UNAVAILABLE_COPY='语音合成（TTS）服务不可用，无法确认本场音色。请检查语音合成服务（8002/8004）是否运行，或到管理后台查看服务监控后重试。';
  // #923：TTS 返回 500/全静音时，编导台不能继续宣称“正在播报/已上屏/会场未静音”。
  // 只认服务端 speech/tts_error，不与 #924 渲染降级混用。
  function speechIssue(s,board){
    const sp=s&&typeof s.speech==='object'?s.speech:null;
    let degraded=false,error='';
    if(sp&&(sp.degraded===true||sp.error)){degraded=true;error=String(sp.error||'').trim();}
    if(board&&board.ttsError){degraded=true;if(!error)error=String(board.ttsError||'').trim();}
    if(!degraded)return null;
    const silent=/静音/.test(error)||!!(sp&&sp.silent===true);
    const short=error&&error.length>90?error.slice(0,87)+'…':error;
    const reason=short?('原因：'+short+(/[。.!！?？]$/.test(short)?'':'。')):'';
    return {
      error,silent,
      title:silent?'语音只输出了静音，本句未播':'语音合成失败，本句未播',
      detail:reason+'当前现场无声。请检查语音合成服务（8002/8004）或主持音色后重试；恢复前本句不会记为已播报。',
      label:silent?'语音只输出静音 · 当前无声':'语音合成失败 · 当前无声'
    };
  }
  function speechRetryScript(board,cue){
    return String(board?.speechScript||board?.script||cue?.content||'').trim();
  }
  let full=false,phase='unknown',phaseObserved=false,plan=null,cursor=0,step='preview',samplePlan=false,active='',busy=false,pending='';
  let bootGateDone=false;
  const bootGateSince=performance.now();
  function initialBootPending(){
    if(full||bootGateDone||!guidedEntry)return false;
    if(performance.now()-bootGateSince>3500){bootGateDone=true;return false;}
    const st=authority();
    const statePending=!st.connected&&!st.lastError&&!window.KunyuRehearsal?.authRequired;
    const planPending=window.__kunyuPlanRestorePending===true;
    const phasePending=!phaseObserved;
    if(!statePending&&!planPending&&!phasePending){bootGateDone=true;return false;}
    return true;
  }
  let sample=null,sampleScreen=null,sampleTimer=0,sampleFailed=false,voice='',openingFocus=null;
  let speechRetrying=false,speechRetryAt=0,speechRetryTimer=0;
  function resetSpeechRetry(){
    if(speechRetryTimer){clearTimeout(speechRetryTimer);speechRetryTimer=0;}
    speechRetrying=false;speechRetryAt=0;
  }
  let localAudioPlayed=false,openingSampleSkipped=false,openingSampleFailed=false;
  const needsOpeningSample=()=>!!mounted&&!localAudioPlayed&&!openingSampleSkipped;
  const openingSampleVoice='zh_meet_f01'; // Fixed approved sample, never the programme's selected voice.
  let stageOpenUntil=0,stageOpenTimer=0;
  const OPENING_CHECK_LIMIT=8000;
  const OPENING_SETTLE_LIMIT=5000;
  let openingCheck=null,openingCheckIssue='';
  const checkingOpening=attempt=>openingCheck===attempt&&!attempt.abort.signal.aborted&&performance.now()<attempt.until;
  const openingCheckCopy=attempt=>{
    const state=attempt.part==='state';
    return [state?'正在核对现场…':'正在检查开会服务…',attempt.slow?
      (state?mounted?'仍在核对画面和会议状态，不会自动开会。':'仍在等大屏和本场会议状态。只核对，不会开会。':'仍在等开会服务回复。只核对，不会开会。'):
      '只核对，不会开会。'];
  };
  const focusAvailable=()=>!document.hidden&&!document.querySelector('dialog[open]')&&
    [document.body,$('guideNext')].includes(document.activeElement);
  document.addEventListener('focusin',()=>{if(openingFocus&&!focusAvailable())openingFocus=null;});
  let autoOpening=null,autoOpeningTimer=0;
  let availability=null,loading=false,availabilityReason='',availabilityDetail='',openGuard=null,opened=null,replacement=false,recovery='',localUntil=0;
  let openingSettleTimer=0,openingSettleSince=0;
  let syncBusy=false,syncAt=0,syncTimer=0,syncingSince=0;
  let acquireBusy=false,acquireTimer=0,acquireFailures=0,acquireBlocked=false,acquireRetryAt=0;
  const ACQUIRE_RETRY_LIMIT=3;
  let proofTimer=0,proofBusy=false;
  let surfaceExpanded=false;
  let timingState=null,timingTimer=0,agendaRenderedKey='',endCopyTimer=0;
  let endedStateAt=0,endedStatePending=false;
  function clockText(seconds,hours=false){
    const n=Math.max(0,Math.floor(seconds)),h=Math.floor(n/3600),m=Math.floor((n%3600)/60),s=n%60;
    return h>0?h+':'+String(m).padStart(2,'0')+':'+String(s).padStart(2,'0'):
      String(m).padStart(2,'0')+':'+String(s).padStart(2,'0');
  }
  function paintTiming(){
    const node=$('guideTiming');if(!node)return;
    const st=timingState;
    if(!st||!st.cue||st.mode==='ended'){show('guideTiming',false);return;}
    const minutes=Number(st.cue.minutes)||0,planned=minutes*60,parts=[];
    let overtime=false;
    if(st.mode==='live'){
      const t=st.timing&&st.timing.cueId===st.cue.id?st.timing:null;
      const delta=t?Math.max(0,(performance.now()-t.at)/1000):0;
      let elapsed=null,remaining=null,totalElapsed=null;
      if(t){
        if(Number.isFinite(t.itemElapsedSec))elapsed=t.itemElapsedSec+delta;
        else if(t.itemStartedAt>0){const d=Date.now()/1000-t.itemStartedAt;if(d>=0&&d<86400)elapsed=d;}
        if(Number.isInteger(t.itemRemainingSec))remaining=t.itemRemainingSec-Math.floor(delta);
        else if(elapsed!==null&&planned>0)remaining=planned-elapsed;
        if(t.startedAt>0){const d=Date.now()/1000-t.startedAt;if(d>=0&&d<86400)totalElapsed=d;}
      }
      if(elapsed!==null){
        overtime=remaining!==null&&remaining<0;
        parts.push('本环节 '+clockText(elapsed)+(planned?' / '+clockText(planned):''));
        if(overtime)parts.push('超时 '+clockText(-remaining));
        else if(remaining!==null&&planned)parts.push('剩余 '+clockText(remaining));
      }else{
        if(planned)parts.push('计划 '+minutes+' 分钟');
        parts.push('计时待同步');
      }
      if(totalElapsed!==null)parts.push('全场 '+clockText(totalElapsed)+(st.totalPlannedSec?' / '+clockText(st.totalPlannedSec,true):''));
      else if(st.totalPlannedSec)parts.push('全场计划 '+clockText(st.totalPlannedSec,true));
    }else{
      if(planned)parts.push('预计 '+minutes+' 分钟');
      if(st.totalPlannedSec)parts.push('全场计划 '+clockText(st.totalPlannedSec,true));
    }
    const value=parts.filter(Boolean).join(' · ');
    node.classList.toggle('is-over',overtime);
    show('guideTiming',!!value);
    if(node.textContent!==value)node.textContent=value;
  }
  function paintScriptFade(){
    const node=$('guideScript'),fade=$('guideScriptFade');if(!node||!fade)return;
    const scrollable=node.scrollHeight>node.clientHeight+2;
    const clipped=scrollable&&node.scrollTop+node.clientHeight<node.scrollHeight-2;
    const wrap=node.closest('.dg-script-wrap');
    if(wrap)wrap.classList.toggle('is-scrollable',scrollable);
    node.classList.toggle('is-clipped',clipped);
    fade.hidden=!clipped;
  }
  const agendaDialog=$('guideAgendaDialog');
  function closeAgendaDialog(){
    if(agendaDialog?.open)agendaDialog.close();
    $('guidePosition')?.setAttribute('aria-expanded','false');
  }
  function renderAgendaDialog(mode,list,at){
    const host=$('guideAgendaList');if(!host)return;
    const key=JSON.stringify([mode,at,list.map(c=>[c.id,title(c),Number(c.minutes)||0])]);
    if(key===agendaRenderedKey)return;agendaRenderedKey=key;
    text('guideAgendaHint',mode==='live'?'会议进行中，只能查看当前环节；推进请用底部主按钮。':'选择要预览的环节，不会切换观众画面。');
    host.replaceChildren(...list.map((cue,index)=>{
      const li=document.createElement('li'),row=document.createElement('button');
      row.type='button';row.className='dg-agenda-row';row.dataset.guideAgendaCue=cue.id;
      const current=index===at,next=at>=0&&index===at+1,done=at>=0&&index<at;
      if(current)row.setAttribute('aria-current','step');
      if(done)row.classList.add('is-done');if(next)row.classList.add('is-next');
      const num=document.createElement('span');num.className='dg-cue-num';num.textContent=String(index+1).padStart(2,'0');
      const body=document.createElement('span');body.className='dg-agenda-body';
      const name=document.createElement('span');name.className='dg-agenda-name';name.textContent=title(cue);
      const meta=document.createElement('span');meta.className='dg-agenda-meta';
      meta.textContent=(Number(cue.minutes)||0)+' 分钟'+(next?' · 下一项':done?' · 已完成':'');
      body.append(name,meta);row.append(num,body);
      row.disabled=mode==='live'&&!current;
      if(mode==='live'&&!current)row.title='会议进行中，只能由底部主按钮推进';
      row.setAttribute('aria-label',String(index+1).padStart(2,'0')+' '+title(cue)+'，'+(Number(cue.minutes)||0)+' 分钟'+(current?'，当前环节':''));
      li.append(row);return li;
    }));
  }
  function syncAgendaDialog(mode,list,at){
    if(!agendaDialog?.open)return;
    renderAgendaDialog(mode,list,at);
  }
  function openAgendaDialog(){
    if(full||!agendaDialog)return;
    const mode=document.body.dataset.guide;
    if(!['local','ready','live'].includes(mode))return;
    const list=playable();
    const at=mode==='live'?list.findIndex(c=>c.id===agendaBoard?.guideView?.().cue?.id):Math.min(cursor,list.length-1);
    agendaRenderedKey='';renderAgendaDialog(mode,list,at);
    if(!agendaDialog.open)agendaDialog.showModal();
    $('guidePosition')?.setAttribute('aria-expanded','true');
    try{$('guideAgendaClose')?.focus({preventScroll:true});}catch(_){}
  }
  const plainAudience=value=>String(value||'')
    .replace(/[，,]?\s*本次未开会[。.]?/g,'').replace(/[，,]?\s*未开会[。.]?/g,'')
    .replace(/「重试大屏开场」/g,'「开始会议」').replace(/「在大屏开始会议」/g,'「开始会议」')
    .replace(/\s+/g,' ').trim()||'观众大屏尚未确认。';
  const displayCopy=value=>String(value||'')
    .replace(/「重试大屏开场」/g,'「开始会议」').replace(/「在大屏开始会议」/g,'「开始会议」');
  const authority=()=>window.KunyuRehearsal?.status()||{};
  const onAir=()=>['discussing','closing','uncertain'].includes(phase);
  let liveSessionRundown='',liveSessionCheckAt=-1e9;
  function refreshLiveSession(){
    if(!sessionScoped||!onAir()||performance.now()-liveSessionCheckAt<3000)return;
    liveSessionCheckAt=performance.now();
    try{
      Promise.resolve(KunyuRehearsal.getMeetingSession?.()).then(rec=>{
        liveSessionRundown=String(rec?.rundown_id||'');
        if(sessionScoped&&onAir()&&liveSessionRundown&&liveSessionRundown!==rundownId)sync();
      }).catch(()=>{});
    }catch(_){}
  }
  const foreignLiveMeeting=()=>{
    if(!sessionScoped)return false;
    const v=agendaBoard?.guideView?.();
    const run=v?.rundown||liveSessionRundown||'';
    return onAir()&&!!run&&run!==rundownId;
  };
  const explicitPlan=()=>window.KunyuExplicitPlan?.state?.()||null;
  const explicitPhase=()=>{const s=explicitPlan();return s?.active?s.phase:'';};
  const explicitBlocked=()=>!!window.KunyuExplicitPlan?.blocked?.();
  const explicitLiveConflict=()=>explicitPhase()==='live-conflict';
  const selected=()=>!!rundownId&&acceptedCues===cues&&!rundownProblem;
  const playable=()=>cues.filter(c=>Number(c.minutes)>0);
  const title=cue=>cue?.title||'未命名环节';
  const asMeetingMs=value=>{const n=Number(value);return Number.isFinite(n)&&n>0?(n<1e12?n*1000:n):0;};
  const pad2=n=>String(n).padStart(2,'0');
  const dayKey=ms=>{const d=new Date(ms);return d.getFullYear()+'-'+pad2(d.getMonth()+1)+'-'+pad2(d.getDate());};
  const endClockText=ms=>{const d=new Date(ms);return pad2(d.getHours())+':'+pad2(d.getMinutes());};
  function endRangeText(start,end){
    if(!start||!end||end<start)return '';
    if(dayKey(start)===dayKey(end))return endClockText(start)+' – '+endClockText(end);
    const day=ms=>dayKey(ms).slice(5).replace('-','/');
    return day(start)+' '+endClockText(start)+' – '+day(end)+' '+endClockText(end);
  }
  function endDurationText(start,end){
    if(!start||!end||end<start)return '';
    const sec=Math.round((end-start)/1000);
    if(sec<60)return sec+' 秒';
    const min=Math.floor(sec/60);
    if(min<60)return min+' 分钟';
    const h=Math.floor(min/60),m=min%60;
    return h+' 小时'+(m?' '+m+' 分钟':'');
  }
  function refreshEndedState(s){
    if(s?.meeting?.state==='closed'&&s.meeting?.ended_at)return;
    if(endedStatePending||performance.now()-endedStateAt<1500)return;
    if(typeof KunyuRehearsal?.freshState!=='function')return;
    endedStatePending=true;endedStateAt=performance.now();
    let request;
    try{request=KunyuRehearsal.freshState();}catch(_){request=null;}
    Promise.resolve(request).catch(()=>{}).finally(()=>{endedStatePending=false;sync();});
  }
  function paintEndSummary(mode,s,board,list){
    if(mode!=='ended'){show('guideEndSummary',false);show('guideEndBadge',false);return;}
    refreshEndedState(s);
    const started=asMeetingMs(s?.meeting?.started_at),ended=asMeetingMs(s?.meeting?.ended_at);
    const planTitle=String(window.KunyuRehearsalPlan?.titleFor?.(rundownId)||'').trim();
    const meetingTitle=String(s?.meeting?.title||'').trim();
    const range=endRangeText(started,ended),duration=endDurationText(started,ended);
    const hasMinutes=!!board?.minutes;
    const rehearsal=!!(s?.meeting?.rehearsal||s?.meeting?.mode==='rehearsal'||s?.meeting?.kind==='rehearsal');
    text('guideEndName',planTitle||meetingTitle||'本场会议');
    text('guideEndRange',range);show('guideEndRangeWrap',!!range);
    text('guideEndDuration',duration);show('guideEndDurationWrap',!!duration);
    text('guideEndAgenda',list.length?list.length+' 项':'');show('guideEndAgendaWrap',!!list.length);
    const stateNode=$('guideEndState');
    if(stateNode)stateNode.dataset.tone=hasMinutes?'ready':'pending';
    text('guideEndStateText',hasMinutes?'本场纪要已生成，可查看或复制链接':'纪要整理中，完成后可在会议纪要查看');
    show('guideEndSummary',true);
    show('guideEndBadge',rehearsal);
    show('guideEndActions',true);
    show('guideNewMeeting',true);
    show('guideCopyMinutes',hasMinutes);
    const copy=$('guideCopyMinutes');
    if(copy&&!copy.dataset.label)copy.dataset.label=copy.textContent;
  }
  const checkKey='kunyu.simple-opening.v1';
  try{
    const saved=JSON.parse(sessionStorage.getItem(checkKey)||'null');
    if(saved&&saved.rundown_id===rundownId)openGuard=saved;
    else if(saved)sessionStorage.removeItem(checkKey);
  }catch(_){}
  const protect=data=>{
    openGuard=data;
    if(!data){
      clearTimeout(openingSettleTimer);openingSettleTimer=0;openingSettleSince=0;replacement=false;
    }
    try{if(data)sessionStorage.setItem(checkKey,JSON.stringify(data));else sessionStorage.removeItem(checkKey)}catch(_){}
  };
  const api='./api/show/rundown/start';
  function stopSample(){
    const clip=sample;
    sample=null;sampleScreen=null;sampleFailed=false;
    clearTimeout(sampleTimer);sampleTimer=0;
    if(clip){clip.onended=clip.onerror=clip.ontimeupdate=null;clip.pause();clip.removeAttribute('src');clip.load();}
    text('guideAudio','试听样音');
    text('guideAudioState','');
  }
  function settleSampleAction(focusStart=false){
    const screen=mounted,primary=$('guideNext');
    localUntil=performance.now()+450;sync();
    setTimeout(()=>{
      sync();
      if(focusStart&&screen===mounted&&active==='start'&&focusAvailable()&&!primary.disabled&&!primary.hidden)
        primary.focus({preventScroll:true});
    },455);
  }
  async function playSample(opening=false){
    if(sample){stopSample();if(opening)settleSampleAction();return;}
    if(document.hidden||KunyuRehearsal.state?.meeting?.running||listening())return;
    if(opening?(active!=='openingSample'||!needsOpeningSample()):
        document.body.dataset.guide!=='local'||!Object.hasOwn(voiceSamples,voice))return;
    const id=opening?openingSampleVoice:voice;
    const clip=sample=new Audio('./assets/demo-voice-samples/'+id+'.wav');
    sampleScreen=opening?mounted:null;
    if(opening)openingSampleFailed=false;
    let progressed=0;
    const failed=message=>{
      if(sample!==clip)return;
      stopSample();
      if(opening){openingSampleFailed=true;settleSampleAction();return;}
      sampleFailed=true;text('guideAudio','重新试听');text('guideAudioState',message);
    };
    const deviceError=()=>failed('样音未能播放。请检查本机声音设置后重试。');
    const watch=()=>{
      clearTimeout(sampleTimer);
      sampleTimer=setTimeout(()=>failed('样音没有播放进度。请检查本机声音设置后重试。'),5000);
    };
    clip.onerror=deviceError;
    clip.onended=()=>{
      if(sample!==clip)return;
      // A running, unmuted media element reaching its end is a local
      // sample result, never an assertion about what anyone actually heard.
      if(!clip.ended||!(progressed>=0.15)||clip.error||clip.muted||!(clip.volume>0))return deviceError();
      localAudioPlayed=true;
      stopSample();
      if(opening)settleSampleAction();
    };
    clip.ontimeupdate=()=>{
      if(sample!==clip||clip.paused||clip.error||clip.muted||!(clip.volume>0)||clip.currentTime<=progressed)return;
      progressed=clip.currentTime;watch();
      if(!opening&&progressed>=0.15)text('guideAudioState','仅本机播放 · '+voiceSamples[id]);
    };
    text('guideAudio','停止试听');
    text('guideAudioState','正在加载样音…');
    watch();
    try{const playback=clip.play();if(opening)sync();await playback;}catch(_){deviceError();}
  }
  $('guideAudio').onclick=()=>playSample();
  navigator.mediaDevices?.addEventListener?.('devicechange',()=>{
    localAudioPlayed=openingSampleSkipped=openingSampleFailed=false;
    stopSample();stopAudition();sync();
  });
  document.addEventListener('visibilitychange',()=>{if(document.hidden){openingFocus=null;stopSample();}});
  window.addEventListener('pagehide',()=>{openingFocus=null;stopSample();});
  $('guideDetails').addEventListener('toggle',()=>{if(!$('guideDetails').open&&!sampleScreen)stopSample();});

  // Local rehearsal owns one clip at a time. Neither accepting an HTTP
  // request nor resolving play() means that a line actually finished.
  let audition=null;
  const listening=()=>['loading','playing'].includes(audition?.state);
  const playError='未能播放，请检查本机声音设置后重试。';
  const wings=(phase,clip,blob)=>window.KunyuRehearsalWings?.phase(phase,clip,blob);
  function releaseClip(a){
    clearTimeout(a.timeout);
    a.abort?.abort();
    if(a.clip){
      a.clip.onended=a.clip.onerror=a.clip.ontimeupdate=null;
      a.clip.pause();a.clip.removeAttribute('src');a.clip.load();a.clip=null;
    }
    if(a.url){URL.revokeObjectURL(a.url);a.url='';}
    wings('idle');
  }
  function resetAudition(){
    if(audition)releaseClip(audition);
    audition=null;
  }
  const currentCue=()=>playable()[cursor];
  const rehearsalKey=()=>JSON.stringify([rundownId,hostPreviewKey(),preparedHost(),currentCue()?.id,currentCue()?.content]);
  function canListen(){
    return !full&&!busy&&!openGuard&&!onAir()&&!document.hidden&&document.body.dataset.guide==='local'&&
      !KunyuRehearsal.state?.meeting?.running&&(selected()||samplePlan)&&!!currentCue()?.content?.trim();
  }
  function partsOf(line){
    // The preview endpoint is limited to 1,200 code points, shorter than a cue.
    const chars=Array.from(line.trim()),parts=[];
    while(chars.length){
      let n=Math.min(1200,chars.length);
      if(chars.length>n)while(n>600&&!/[。！？；，、\n]/.test(chars[n-1]))n--;
      const part=chars.splice(0,n).join('').trim();
      if(part)parts.push(part);
    }
    return parts;
  }
  // The server requests WAV. Reject an empty or all-silent PCM data chunk
  // before play(); an advancing media clock alone would accept silence.
  async function silentWave(blob){
    const bytes=new Uint8Array(await blob.arrayBuffer()),v=new DataView(bytes.buffer);
    if(bytes.length<44||v.getUint32(0)!==0x52494646||v.getUint32(8)!==0x57415645)return false;
    let silence=null;
    for(let pos=12;pos+8<=bytes.length;){
      const tag=v.getUint32(pos),size=v.getUint32(pos+4,true),from=pos+8;
      if(from+size>bytes.length)return true;
      if(tag===0x666d7420&&size>=16){
        const format=v.getUint16(from,true),bits=v.getUint16(from+14,true);
        if(format===1||format===3)silence=bits===8?128:0;
      }
      if(tag===0x64617461&&silence!==null){
        for(let i=from;i<from+size;i++)if(bytes[i]!==silence)return false;
        return true;
      }
      pos=from+size+(size&1);
    }
    return silence!==null;
  }
  function beginAudition(){
    if(!canListen()||listening())return;
    stopSample();
    if(audition?.state==='blocked'&&audition.key===rehearsalKey()){
      playPart(audition);return;
    }
    resetAudition();
    audition={key:rehearsalKey(),parts:partsOf(currentCue().content),index:0};
    playPart(audition);
  }
  async function playPart(a){
    if(a!==audition||!canListen()||a.key!==rehearsalKey())return;
    a.state='loading';a.seconds=0;a.message='';sync();
    const current=()=>a===audition&&canListen()&&a.key===rehearsalKey();
    const fail=message=>{
      if(audition!==a)return;
      releaseClip(a);a.state='failed';a.message=message;sync();
    };
    const watch=(ms,message)=>{
      clearTimeout(a.timeout);a.timeout=setTimeout(()=>fail(message),ms);
    };
    try{
      if(!a.clip){
        const headers={'Content-Type':'application/json'};
        const body={text:a.parts[a.index]};
        if(preparedHost()){
          const version=window.KunyuRehearsalPlan.versionOf(rundownId);
          if(!Number.isSafeInteger(version)||version<1)return fail('还没同步主持人设置，请先同步节目单。');
          body.rehearsal={rundown_id:rundownId,version};
          const token=window.KunyuControlToken?.get?.();
          if(token)headers['X-Control-Token']=token;
        }
        a.abort=new AbortController();
        watch(30000,'生成台词超时，请重试。');
        const response=await fetch('./api/tts/preview',{method:'POST',headers,body:JSON.stringify(body),
          signal:a.abort.signal,redirect:'error',cache:'no-store'});
        if(!current()||a.state!=='loading')return;
        if(response.status===409)return fail('节目单已更新，请重新载入后再听。');
        const blob=await ttsPreview.readAudio(response,44);
        if(await silentWave(blob))return fail('没有合成有效声音，请重试。');
        if(!current()||a.state!=='loading')return;
        a.url=URL.createObjectURL(blob);
        const clip=a.clip=new Audio(a.url);
        let last=0;
        clip.onerror=()=>{if(current()&&a.clip===clip)fail(playError);};
        clip.ontimeupdate=()=>{
          if(!current()||a.clip!==clip||clip.paused||clip.error||clip.muted||clip.volume===0||clip.currentTime<=last)return;
          last=clip.currentTime;watch(6000,'播放没有进度，请检查本机声音后重试。');
          if(a.state!=='playing'||Math.floor(last)!==a.seconds){
            if(a.state!=='playing')wings('reply',clip,blob);
            a.state='playing';a.seconds=Math.floor(last);sync();
          }
        };
        clip.onended=()=>{
          if(!current()||a.clip!==clip)return;
          if(!clip.ended||!last||clip.error||clip.muted||!clip.volume)return fail('未确认本机播放，请重试。');
          releaseClip(a);
          if(++a.index<a.parts.length){playPart(a);return;}
          localAudioPlayed=true;a.state='done';sync();
        };
      }
      watch(6000,'播放没有进度，请检查本机声音后重试。');
      await a.clip.play();
    }catch(error){
      if(!current()||!listening())return;
      if(error.name==='NotAllowedError'&&a.clip){
        clearTimeout(a.timeout);a.state='blocked';sync();return;
      }
      fail(a.clip?playError:ttsPreview.message(error));
    }
  }
  function stopAudition(){
    if(!audition||['done','skipped'].includes(audition.state))return;
    resetAudition();sync();
  }
  $('guideSkip').onclick=()=>{
    if(!canListen()||listening())return;
    stopSample();resetAudition();
    audition={key:rehearsalKey(),state:'skipped'};sync();
  };
  $('guideReplay').onclick=beginAudition;
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stopAudition();});
  window.addEventListener('pagehide',stopAudition);
  function localVoice(){
    const a=audition;
    if(!a)return '';
    if(a.state==='done')return '本机已播完';
    if(a.state==='skipped')return '已跳过试听';
    if(a.state==='failed')return a.message;
    if(a.state==='blocked')return '浏览器拦截了声音，请点播放。';
    const part=a.parts.length>1?' · '+(a.index+1)+'/'+a.parts.length+' 段':'';
    return (a.state==='playing'?'本机播放中 · '+a.seconds+' 秒':'正在准备本段语音…')+part;
  }
  // A programme preview can use a painted canvas OR a loaded still. A
  // completed sound clip is never proof of either. Bypass is per cue only.
  let artFailed=false,artTimer=0,artGap='',skippedArt=null;
  const deckPages=new Map();
  const deckKey=cue=>cue?.deck?JSON.stringify([rundownId||'',cue.id,cue.deck.id]):'';
  function deckPageOf(cue){
    const deck=cue?.deck;
    if(!deck)return 0;
    const pages=Math.max(1,Math.min(50,Number(deck.pages)||1));
    const stored=deckPages.get(deckKey(cue));
    if(Number.isInteger(stored)&&stored>=1&&stored<=pages)return stored;
    const start=Number(deck.startPage)||1;
    return Math.max(1,Math.min(pages,start));
  }
  function turnDeckPage(step){
    if(full||![1,-1].includes(step))return;
    const mode=document.body.dataset.guide;
    if(!['local','ready','live'].includes(mode))return;
    const cue=mode==='live'?agendaBoard?.guideView?.().cue:currentCue();
    if(!cue?.deck)return;
    const page=deckPageOf(cue),next=Math.max(1,Math.min(Number(cue.deck.pages)||1,page+step));
    // Viewing another page is private to this desk; it never sends a stage command.
    if(next===page)return;
    deckPages.set(deckKey(cue),next);
    sync();
  }
  // 直播预览改由 director-mirror.js 按权威 ShowState 只读投影，不再嵌入第二份舞台页。
  function previewSurface(mode,cue,s,picture,renderIssue=null,speechIssueNow=null){
    const image=$('guideArt'),card=$('guideCard');
    const surfaceNode=$('guideSurface');
    const renderBad=mode==='live'&&!!renderIssue;
    const speechBad=mode==='live'&&!!speechIssueNow;
    const degraded=renderBad||speechBad;
    const progG=s?.graphic?.program;
    const progDeck=!!(progG&&progG.kind==='deck'&&progG.id);
    const progMat=!!(progG&&progG.kind==='material'&&String(progG.text||'').trim());
    const progActive=!full&&(progDeck||progMat)&&(mode==='live'||mode==='ready'||mode==='local');
    if(surfaceNode)surfaceNode.dataset.graphicDeck=(mode==='live'?progDeck:progDeck&&progActive)?'1':'0';
    if(mode==='live'||progActive){
      const visible=!full;
      const info=window.KunyuDirectorMirror?.render({
        active:visible,visible,surface:surfaceNode,state:s,full,avatarId:activeAvatar?.id||'',
      })||{};
      const onair=visible&&!degraded&&!!info.onair;
      const relation=degraded?'degraded':onair?'onair':'pending';
      if(surfaceNode&&surfaceNode.dataset.relation!==relation)surfaceNode.dataset.relation=relation;
      let tag='';
      if(!visible)tag='计划画面 · 待切换';
      else if(renderBad&&speechBad)tag='当前环节 · 画面不可用 · 语音失败';
      else if(renderBad)tag='当前环节 · 仅语音（画面不可用）';
      else if(speechBad)tag='当前环节 · 语音失败（未播报）';
      else if(mode!=='live'&&progDeck){
        const pg=Math.max(1,Number(KunyuRehearsal?.plannedProgramPage?.()||progG.page)||1);
        const tot=Math.max(1,Number(progG.pages)||1);
        tag='已投屏文稿'+(tot>1?' · 第 '+pg+' / '+tot+' 页':'');
      }else if(mode!=='live'&&progMat){
        tag='已投屏文字资料';
      }else tag=info.tag||'预览同步中…';
      text('guideSurfaceTag',!visible?'':tag);
      show('guideSurfaceTag',visible);
      show('guideSurface',visible);
      return;
    }
    window.KunyuDirectorMirror?.deactivate?.();
    const visible=!!cue&&!full&&(mode==='local'||mode==='ready'||picture===true);
    const relation='pending';
    if(surfaceNode&&surfaceNode.dataset.relation!==relation)surfaceNode.dataset.relation=relation;
    const tag='计划画面 · 待切换';
    text('guideSurfaceTag',!visible?'':tag);
    show('guideSurfaceTag',visible);
    const stageNode=$('agendaProgrammeStage');if(stageNode)stageNode.hidden=false;
    const pair=mode==='live'?null:preparedHost();
    const presenter=(mode!=='live'&&presenterDraft())||s.display?.presenter;
    const face=pair?.avatar_id||(presenter==='native'?activeAvatar?.id:'a924-glide-b');
    const deck=cue?.deck||null;
    if(surfaceNode)surfaceNode.dataset.graphicDeck=deck?'1':'0';
    const page=deck?deckPageOf(cue):0;
    /* 会议进行中默认展示小泰画面；大屏若仍是旧标题卡，编导台也先显示小泰预览。 */
    const avatar=visible&&!deck&&(cue.kind==='fixed'||mode==='live');
    const silver=avatar&&face==='a924-glide-b';
    const src=!visible?'':deck?'./api/show/decks/'+encodeURIComponent(deck.id)+'/'+page+'.jpg':
      !avatar?'':silver?'':face?'./api/avatar/'+encodeURIComponent(face)+'/thumbnail':'';
    // Preview follows the same effective-voice theme as the stage canvas.
    const baseVoice=String(pair?.voice||s?.voice||s?.display?.voice||'').trim();
    const cueVoice=String(cue?.voice||'').trim();
    const previewVoice=cueVoice||(cue&&String(cue.title||'').includes('颁奖')?'zh_xt_m_yunyang':baseVoice);
    const previewTheme=window.KunyuA924Geometry?.themeFor?.({voice:previewVoice})||
      (/(^|[_.-])(m\d+|male|man|yunyang)([_.-]|$)/i.test(previewVoice)?'male':'female');
    if(surfaceNode&&surfaceNode.dataset.theme!==previewTheme)surfaceNode.dataset.theme=previewTheme;
    if(stageNode){
      if(stageNode.dataset.theme!==previewTheme)stageNode.dataset.theme=previewTheme;
      if((stageNode.dataset.voice||'')!==previewVoice)stageNode.dataset.voice=previewVoice;
    }
    show('guideSurface',visible);
    const showCard=visible&&!avatar&&!deck;
    show('guideCard',showCard);
    const showPager=visible&&!!deck&&!showCard;
    show('guideDeckPager',showPager);
    if(showPager){
      const pages=Math.max(1,Math.min(50,Number(deck.pages)||1));
      text('guideDeckPage',page+' / '+pages);
      $('guideDeckPage').setAttribute('aria-label','幻灯片第 '+page+' 页，共 '+pages+' 页');
      $('guideDeckPrev').disabled=page<=1;
      $('guideDeckNext').disabled=page>=pages;
      $('guideDeckPrev').setAttribute('aria-label',page>1?'上一页，第 '+(page-1)+' 页':'上一页');
      $('guideDeckNext').setAttribute('aria-label',page<pages?'下一页，第 '+(page+1)+' 页':'下一页');
    }
    if(showCard)KunyuTitleCard.paint(card,cue.title,cue.titleStyle);
    if(src!==(image.getAttribute('src')||'')){
      clearTimeout(artTimer);artFailed=false;image.hidden=true;
      if(src){
        const settle=ok=>{
          if(image.getAttribute('src')!==src)return;
          clearTimeout(artTimer);artFailed=!ok;image.hidden=!ok;sync();
        };
        image.onload=()=>settle(image.naturalWidth>0&&image.naturalHeight>0);
        image.onerror=()=>settle(false);
        artTimer=setTimeout(()=>settle(false),8000);image.src=src;
      }else{image.onload=image.onerror=null;image.removeAttribute('src');}
    }
    window.KunyuRehearsalWings?.theme?.({voice:previewVoice,theme:previewTheme});
    window.KunyuRehearsalWings?.show(!!silver);
    const painted=silver&&$('agendaProgrammeStage').querySelector('canvas[data-tai]');
    const missing=visible&&!showCard&&image.hidden&&!painted;
    const failed=missing&&!silver&&(!src||artFailed);
    if(mode!=='local'||!missing||skippedArt!==cue)skippedArt=null;
    artGap=mode==='local'&&missing&&!silver&&!skippedArt?(failed?'retry':'wait'):'';
    show('guideImageRetry',failed&&!artGap);
    text('guideFallback',!missing?'':silver||!failed?'正在载入画面…':artGap?'画面未加载':'');
  }
  $('guideDeckPrev').onclick=()=>turnDeckPage(-1);
  $('guideDeckNext').onclick=()=>turnDeckPage(1);
  let stageSyncRaf=0;
  const scheduleStageSync=()=>{if(stageSyncRaf)return;stageSyncRaf=requestAnimationFrame(()=>{stageSyncRaf=0;sync();});};
  new MutationObserver(scheduleStageSync).observe($('agendaProgrammeStage'),
    {subtree:true,attributes:true,attributeFilter:['data-tai']});
  function retryImage(){
    $('guideArt').removeAttribute('src');sync();
  }
  $('guideImageRetry').onclick=retryImage;
  function setSurfaceExpanded(on){
    const node=$('guideSurface');if(!node)return;
    surfaceExpanded=!!on;
    node.classList.toggle('is-expanded',surfaceExpanded);
    document.body.classList.toggle('guide-surface-expanded',surfaceExpanded);
    const button=$('guideEnlarge');if(!button)return;
    button.setAttribute('aria-pressed',String(surfaceExpanded));
    button.setAttribute('aria-label',surfaceExpanded?'退出放大查看':'放大查看计划画面');
    button.title=surfaceExpanded?'退出放大查看（Esc）':'放大查看计划画面';
  }
  $('guideEnlarge').onclick=()=>setSurfaceExpanded(!surfaceExpanded);
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&surfaceExpanded){event.preventDefault();setSurfaceExpanded(false);}
  });
  $('guideCaptions').onclick=async()=>{
    const st=authority(),s=KunyuRehearsal.state||{};
    if(!st.writable||rehearsalSafe()||explicitBlocked()||foreignLiveMeeting())return;
    const on=!!s.captions?.visible&&s.captions.mode!=='off';
    const btn=$('guideCaptions');if(btn)btn.disabled=true;
    try{
      const reply=await KunyuRehearsal.command('captions_set',{visible:!on,mode:s.captions?.mode==='host_only'?'host_only':'all'});
      if(reply?.degraded||!reply?.ack?.acked)throw Error(reply?.ack?.error||'未收到舞台确认');
      note(!on?'字幕已开':'字幕已关','stage');
    }catch(err){note('字幕未生效：'+(err?.message||err),'error')}
    finally{sync()}
  };
  function interruptPlaying(){
    const s=KunyuRehearsal.state||{},st=authority(),board=agendaBoard?.guideView?.();
    return liveVoice(s,st,board)?.playing===true;
  }
  function syncInterruptMode(){
    if(!interruptDialog)return;
    const playing=interruptPlaying();
    const direct=$('guideInterruptDirect'),confirm=$('guideInterruptConfirm'),hint=$('guideInterruptHint');
    interruptDialog.dataset.speaking=String(playing);
    if(direct)direct.hidden=!playing;
    if(confirm)confirm.textContent=playing?'打断并播报':'立即播报';
    if(hint)hint.textContent=playing?
      '当前正在播报：可直接打断，或发送台词打断并播报。':'当前没有播报：可直接发送台词，或先用 AI 生成候选。';
  }
  // #871: the dialog must not wait for the next 2s poll to learn whether the
  // host is already speaking. Refresh both authoritative snapshots (avatar
  // speaking + host brain speaking) on open/submit; cap the wait so a slow
  // status read never delays stopping the operator's line.
  async function refreshInterruptState(){
    const token=++interruptRefreshToken,pending=[];
    try{if(typeof KunyuRehearsal?.freshState==='function')pending.push(Promise.resolve(KunyuRehearsal.freshState()));}catch(_){}
    try{if(typeof agendaBoard?.refresh==='function')pending.push(Promise.resolve(agendaBoard.refresh()));}catch(_){}
    if(pending.length)await Promise.race([Promise.allSettled(pending),new Promise(done=>setTimeout(done,500))]);
    if(token!==interruptRefreshToken)return false;
    if(interruptDialog?.open)syncInterruptMode();
    sync();
    return true;
  }
  function interruptButtons(){return [$('guideInterruptCancel'),$('guideInterruptDirect'),$('guideInterruptConfirm')].filter(Boolean);}
  function setInterruptBusy(value,seq){
    if(value){
      interruptBusy=true;
      if(seq!==undefined)interruptBusySeq=seq;
    }else{
      if(seq!==undefined&&seq!==interruptBusySeq)return;
      interruptBusy=false;
    }
    const busy=interruptBusy;
    for(const btn of [$('guideInterruptDirect'),$('guideInterruptConfirm')].filter(Boolean))btn.disabled=busy;
    const cancel=$('guideInterruptCancel');
    if(cancel){cancel.disabled=false;cancel.textContent=busy?'取消发送':'取消';}
    for(const btn of $('guideInterruptPresets')?.querySelectorAll('button')||[])btn.disabled=busy;
    const ai=$('guideInterruptAi');if(ai)ai.disabled=busy||!!interruptAiController;
    for(const btn of $('guideInterruptAiCandidates')?.querySelectorAll('button')||[])btn.disabled=busy;
  }
  function abortInterruptAi(){
    if(interruptAiController){interruptAiController.abort();interruptAiController=null;}
    interruptAiToken++;
    const btn=$('guideInterruptAi');
    if(btn){btn.disabled=interruptBusy;btn.removeAttribute('aria-busy');btn.textContent='AI 生成打断台词';}
  }
  function resetInterruptAi(){
    abortInterruptAi();
    const list=$('guideInterruptAiCandidates');if(list){list.replaceChildren();list.hidden=true;}
    const status=$('guideInterruptAiStatus');if(status)status.textContent='';
  }
  function interruptError(err){
    const raw=String(err?.message||err||'');
    return /host is not running|会议未运行/i.test(raw)?'会议未开始或已结束':raw;
  }
  // A late AI candidate or a two-step interrupt+speak must only act on the
  // exact meeting, cue and lease the operator opened the dialog for. Safety
  // blackout/mute and a finished meeting immediately invalidate it.
  function interruptContext(){
    const st=authority(),s=KunyuRehearsal.state||{},board=agendaBoard?.guideView?.();
    const safe=rehearsalSafe()||['blackout','emergency_line'].includes(s.program?.scene);
    return {writable:!!st.writable,connected:!!st.connected,
      lease:String(st.leaseId||''),instance:String(s.meeting?.instance_id||''),
      key:String(s.meeting?.meeting_key||''),rundown:String(rundownId||''),
      cue:String(board?.cue?.id||''),live:!!onAir()&&s.meeting?.running===true,
      safe:!!safe};
  }
  function interruptContextValid(expected){
    const now=interruptContext();
    if(full||!expected||!expected.live||!now.writable||!now.connected||!now.live||now.safe)return false;
    return now.lease===expected.lease&&now.instance===expected.instance&&
      now.key===expected.key&&now.rundown===expected.rundown&&now.cue===expected.cue;
  }
  async function readInterruptContext(){
    if(typeof KunyuRehearsal.freshState==='function'){
      try{await KunyuRehearsal.freshState();}catch(_){return null;}
    }
    return interruptContext();
  }
  async function generateInterruptLines(){
    if(interruptAiController||interruptBusy)return;
    const expected=interruptOpened;
    if(!interruptContextValid(expected)){closeInterrupt();return;}
    const st=authority();
    if(!st.writable){if($('guideInterruptAiStatus'))$('guideInterruptAiStatus').textContent='请先接管播控';return;}
    if(!interruptPlaying())await refreshInterruptState();
    if(!interruptDialog?.open)return;
    const board=agendaBoard?.guideView?.(),cue=board?.cue,next=board?.next;
    const cueTitle=String(cue?.title||'').trim()||'会议主持';
    const script=String(cue?.content||'').replace(/\s+/g,' ').trim().slice(0,100);
    const nextTitle=next?String(next.title||'').trim():'';
    const instruction=interruptPlaying()?
      '当前会议主持人正在播报，生成一句自然、简短、不抢话的打断串词。':
      '当前会议没有正在播报，生成一句自然、简短的开场或补充播报台词。';
    const brief=(instruction+'当前环节：'+cueTitle+
      (script?'（'+script+'）':'')+(nextTitle?'；下一项：'+nextTitle:'')+'。只输出 1 句，不加说明或 Markdown。').slice(0,300);
    const ctrl=new AbortController(),token=++interruptAiToken;
    interruptAiController=ctrl;
    const btn=$('guideInterruptAi'),list=$('guideInterruptAiCandidates'),status=$('guideInterruptAiStatus');
    if(btn){btn.disabled=true;btn.setAttribute('aria-busy','true');btn.textContent='AI 生成中…';}
    if(list){list.replaceChildren();list.hidden=true;}
    if(status)status.textContent='正在结合当前环节生成打断台词…';
    let timedOut=false;
    const deadline=setTimeout(()=>{timedOut=true;ctrl.abort();},35000);
    try{
      const headers={'Content-Type':'application/json'};
      try{const tokenHint=localStorage.getItem('kunyu_control_token_v1');if(tokenHint)headers['X-Control-Token']=tokenHint;}catch(_){}
      const resp=await fetch(new URL('api/programme/copy-assist',location.href),{method:'POST',
        credentials:'same-origin',mode:'same-origin',redirect:'error',headers,signal:ctrl.signal,
        body:JSON.stringify({field:'speech',mode:'generate',cue:cueTitle.slice(0,160),text:'',brief,limit:400})});
      if(interruptAiController!==ctrl||token!==interruptAiToken||!interruptDialog?.open)return;
      if(!interruptContextValid(expected)){closeInterrupt();return;}
      if(resp.status!==200){
        const plain={401:'请先在编导台授权。',403:'请从已授权的编导台入口重试。',429:'AI 正忙，请稍后重试。'}[resp.status];
        throw Error(plain||'AI 暂不可用，请稍后重试。');
      }
      const data=await resp.json();
      if(interruptAiController!==ctrl||token!==interruptAiToken||!interruptDialog?.open)return;
      if(!interruptContextValid(expected)){closeInterrupt();return;}
      const raw=typeof data?.text==='string'?data.text.trim():'';
      if(!raw||raw.length>400)throw Error('生成结果为空或过长，请重试。');
      const seen=new Set(),lines=[];
      for(const part of raw.split(/\r?\n/)){
        const line=part.replace(/^\s*(?:[-•*]|\d+[.、)])\s*/,'').replace(/^["“”'‘’]+|["“”'‘’]+$/g,'').trim();
        if(line&&line.length<=400&&!seen.has(line)){seen.add(line);lines.push(line);}
        if(lines.length>=3)break;
      }
      if(!lines.length)throw Error('生成结果为空或过长，请重试。');
      if(list){
        list.replaceChildren(...lines.map(line=>{
          const b=document.createElement('button');b.type='button';b.dataset.interruptAiCandidate=line;b.textContent=line;return b;
        }));
        list.hidden=false;
      }
      if(status)status.textContent=lines.length>1?`已生成 ${lines.length} 条候选，点击填入后可修改。`:'已生成候选，点击填入后可修改。';
    }catch(err){
      if(interruptAiController!==ctrl||token!==interruptAiToken||!interruptDialog?.open)return;
      if(!interruptContextValid(expected)){closeInterrupt();return;}
      const raw=String(err?.message||'');
      const msg=timedOut||err?.name==='AbortError'?'等待超时，请重试。':
        err?.name==='SyntaxError'||err?.name==='TypeError'||/Failed to fetch|NetworkError|Load failed|network error/i.test(raw)?
          '网络连接失败，请检查网络后重试。':
        /[\u4e00-\u9fff]/.test(raw)?raw:'AI 暂不可用，请稍后重试。';
      if(status)status.textContent='AI 生成失败：'+msg+'已保留默认打断台词。';
      if(!interruptInput.value.trim())interruptInput.value=interruptDefaultLine;
    }finally{
      clearTimeout(deadline);
      if(interruptAiController!==ctrl)return;
      interruptAiController=null;
      if(btn){btn.disabled=interruptBusy;btn.removeAttribute('aria-busy');btn.textContent='AI 生成打断台词';}
    }
  }
  $('guideInterrupt').onclick=()=>{
    const st=authority();
    if(!st.writable||!interruptDialog||explicitBlocked()||foreignLiveMeeting())return;
    const ctx=interruptContext();
    if(!ctx.live||ctx.safe){interruptOpened=null;return;}
    interruptOpened=ctx;
    interruptActionToken++;
    resetInterruptAi();
    interruptInput.value=interruptDefaultLine;
    interruptStatus.textContent=interruptBusy?'正在处理上一条打断操作…':'';
    syncInterruptMode();
    if(!interruptDialog.open)interruptDialog.showModal();
    try{interruptInput.focus({preventScroll:true});}catch(_){}
    void refreshInterruptState();
  };
  $('guideInterruptCancel').onclick=()=>{
    interruptActionToken++;
    if(interruptBusy)interruptOpened=null;
    closeInterrupt();
  };
  interruptDialog?.addEventListener('cancel',event=>{
    event.preventDefault();
    $('guideInterruptCancel')?.click();
  });
  interruptDialog?.addEventListener('close',()=>{
    // #980: close is queued natively. A stale close from the previous round
    // can arrive after the operator reopened the dialog; never let it wipe
    // the current draft, focus or open state.
    if(interruptDialog?.open)return;
    interruptActionToken++;
    interruptOpened=null;
    interruptRefreshToken++;
    interruptInput.value='';interruptStatus.textContent='';resetInterruptAi();
  });
  $('guideInterruptPresets')?.addEventListener('click',event=>{
    const btn=event.target.closest?.('[data-interrupt-preset]');
    if(!btn||interruptBusy)return;
    interruptInput.value=btn.getAttribute('data-interrupt-preset')||'';
    interruptStatus.textContent='';
    interruptInput.focus({preventScroll:true});
  });
  $('guideInterruptAiCandidates')?.addEventListener('click',event=>{
    const btn=event.target.closest?.('[data-interrupt-ai-candidate]');
    if(!btn||interruptBusy)return;
    interruptInput.value=btn.getAttribute('data-interrupt-ai-candidate')||'';
    interruptStatus.textContent='';
    interruptInput.focus({preventScroll:true});
  });
  $('guideInterruptAi')?.addEventListener('click',()=>void generateInterruptLines());
  interruptInput?.addEventListener('keydown',event=>{
    if(event.isComposing||event.keyCode===229)return;
    if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)){event.preventDefault();void submitInterrupt();}
  });
  async function interruptOnly(){
    if(interruptBusy)return;
    const expected=interruptOpened;
    if(!interruptContextValid(expected)){closeInterrupt();return;}
    const st=authority();
    if(!st.writable){interruptStatus.textContent='请先接管播控';return;}
    if(!interruptPlaying()){syncInterruptMode();return;}
    const action=++interruptActionToken;
    abortInterruptAi();
    setInterruptBusy(true,action);
    interruptStatus.textContent='正在打断当前播报…';
    try{
      await refreshInterruptState();
      if(action!==interruptActionToken||!interruptDialog?.open)return;
      if(full||!authority().writable){interruptStatus.textContent='请先接管播控';return;}
      const fresh=await readInterruptContext();
      if(action!==interruptActionToken)return;
      if(!fresh){interruptStatus.textContent='会议状态未确认，未打断当前播报。';return;}
      if(!interruptContextValid(expected)){closeInterrupt();return;}
      if(!interruptPlaying()){syncInterruptMode();interruptStatus.textContent='';return;}
      await KunyuRehearsal.post('/api/host/interrupt',{});
      if(action!==interruptActionToken)return;
      closeInterrupt();
      note('已打断当前播报','stage');
    }catch(err){
      if(action===interruptActionToken)interruptStatus.textContent='打断未生效：'+interruptError(err);
    }finally{setInterruptBusy(false,action);}
  }
  async function submitInterrupt(){
    if(interruptBusy)return;
    const expected=interruptOpened;
    if(!interruptContextValid(expected)){closeInterrupt();return;}
    const st=authority();
    if(!st.writable){interruptStatus.textContent='请先接管播控';return;}
    const text=String(interruptInput.value||'').trim();
    if(!text){interruptStatus.textContent='请先输入要播报的台词';interruptInput.focus({preventScroll:true});return;}
    let playing=interruptPlaying();
    const action=++interruptActionToken;
    abortInterruptAi();
    setInterruptBusy(true,action);
    interruptStatus.textContent=playing?'正在打断并播报…':'正在确认播报状态…';
    try{
      await refreshInterruptState();
      if(action!==interruptActionToken||!interruptDialog?.open)return;
      if(full||!authority().writable){interruptStatus.textContent='请先接管播控';return;}
      let fresh=await readInterruptContext();
      if(action!==interruptActionToken)return;
      if(!fresh){interruptStatus.textContent=(playing?'打断播报未生效：':'发送未生效：')+'会议状态未确认';return;}
      if(!interruptContextValid(expected)){closeInterrupt();return;}
      playing=interruptPlaying();
      interruptStatus.textContent=playing?'正在打断并播报…':'正在发送播报…';
      if(playing){try{await KunyuRehearsal.post('/api/host/interrupt',{});}catch(_){/* interrupt:true below also stops */}}
      if(action!==interruptActionToken)return;
      fresh=await readInterruptContext();
      if(action!==interruptActionToken)return;
      if(!fresh){interruptStatus.textContent=(playing?'打断播报未生效：':'发送未生效：')+'会议状态未确认';return;}
      if(!interruptContextValid(expected)){closeInterrupt();return;}
      await KunyuRehearsal.post('/api/host/speak',{text,kind:'manual',interrupt:true});
      if(action!==interruptActionToken)return;
      closeInterrupt();
      note(playing?'已打断当前播报并发送新台词':'已发送新台词','stage');
    }catch(err){
      if(action===interruptActionToken)
        interruptStatus.textContent=(playing?'打断播报未生效：':'发送未生效：')+interruptError(err);
    }finally{setInterruptBusy(false,action);}
  }
  $('guideInterruptDirect').onclick=()=>void interruptOnly();
  $('guideInterruptConfirm').onclick=()=>void submitInterrupt();
  $('guideAudioOnly').onclick=()=>{
    const cue=currentCue();
    if(busy||full||onAir()||openGuard||document.hidden||KunyuRehearsal.state?.meeting?.running||
       !cue||artGap!=='retry'||active!=='retryImage'||listening())return;
    skippedArt=cue;
    if(!selected())samplePlan=true;
    if(cue.content?.trim()&&!['done','skipped'].includes(audition?.state))beginAudition();
    else sync();
  };
  document.addEventListener('DOMContentLoaded',()=>sync(),{once:true});
  function validScreen(s){
    const view=s.stage?.viewport;
    return Number.isFinite(view?.width)&&view.width>0&&Number.isFinite(view.height)&&view.height>0;
  }
  const soundKnown=s=>typeof s.audio?.muted==='boolean'&&typeof s.stage?.output_local_muted==='boolean';

  // A server ACK from an external screen is not a receipt for this iframe.
  // Keep the frame in one slot across workspace changes: moving it would reload it.
  let mounted=null,closedAt=null,deviceAt=0,deviceTimer=0,deviceCaption=null;
  let captionReceipt=null;
  function watchDeviceCaption(screen){
    captionReceipt=null;
    deviceCaption?.abort();
    deviceCaption=screen?new AbortController():null;
    if(!screen)return;
    const {signal}=deviceCaption;
    // A real receiver event updates the one button without waiting for the
    // next poll. Re-read stage authority; never infer anything from event text.
    const changed=e=>{
      if(screen!==mounted||!onAir()||!['start','end'].includes(e.detail?.data?.status))return;
      const {data,text:clipText}=e.detail,doc=screen.contentDocument;
      if(KunyuCaption.isAudience(data))return;
      const identity=captionIdentity(KunyuRehearsal.state||{},authority(),agendaBoard?.guideView?.());
      const clip=compactCaption(clipText);
      // Only a new start observed in the current applied stage context can
      // license mirroring. Never carry an already painted line to a new cue.
      queueMicrotask(()=>{
        if(screen!==mounted||doc!==screen.contentDocument)return;
        const st=authority(),s=KunyuRehearsal.state||{},board=agendaBoard?.guideView?.();
        captionReceipt=data.status==='start'&&!data.cancelled&&identity&&clip&&
          identity===captionIdentity(s,st,board)?{identity,clip}:null;
        sync();
      });
    };
    let paint=null;
    let captionRaf=0;
    const stopCaptionRaf=()=>{if(captionRaf){cancelAnimationFrame(captionRaf);captionRaf=0;}};
    const connect=()=>{
      paint?.disconnect();stopCaptionRaf();
      captionReceipt=null;
      try{
        const doc=screen.contentDocument;
        screen.contentWindow.addEventListener('kunyu-stage-caption',changed,{signal});
        const caption=doc.getElementById('videoCaption');
        if(!caption||signal.aborted)return;
        paint=new MutationObserver(()=>{
          if(captionRaf||document.hidden)return;
          captionRaf=requestAnimationFrame(()=>{
            captionRaf=0;
            if(screen===mounted&&!full&&onAir()){
              const st=authority(),s=KunyuRehearsal.state||{};
              const board=agendaBoard?.guideView?.();
              syncCaption(s,liveVoice(s,st,board),captionIdentity(s,st,board));
            }
          });
        });
        paint.observe(caption,{subtree:true,childList:true,characterData:true,attributes:true,
          attributeFilter:['class','data-caption-source']});
        paint.observe(doc.body,{attributes:true,attributeFilter:['class']});
      }catch(_){}
    };
    signal.addEventListener('abort',()=>{paint?.disconnect();stopCaptionRaf();},{once:true});
    screen.addEventListener('load',connect,{signal});
    connect();
  }
  function waitForDevice(){
    clearTimeout(deviceTimer);
    deviceAt=performance.now();
    const incoming=mounted;
    deviceTimer=incoming?setTimeout(()=>{if(mounted===incoming)sync();},5050):0;
  }
  function canRetryDevice(st,s){
    // Re-opening an idle iframe must never replace a live screen or start media.
    return !!mounted&&!full&&!document.hidden&&step==='ready'&&phase==='idle'&&
      st.connected&&st.writable&&!!st.leaseId&&!st.lastError&&!st.continuityPending&&
      Number.isSafeInteger(s?.revision)&&s?.meeting?.running===false&&s?.stage?.online===false&&!rehearsalSafe();
  }
  function canRetryLink(st,s){
    // A link-only local receiver can be reopened without acquiring a lease;
    // the actual re-open never writes to the stage or starts media.
    return !!mounted&&!full&&!document.hidden&&step==='ready'&&phase==='idle'&&
      st.connected&&!st.lastError&&!st.continuityPending&&
      s?.meeting?.running===false&&s?.stage?.online===false&&!rehearsalSafe();
  }
  function retryAllowed(st,s){
    return canRetryDevice(st,s)||(deviceIssue(s)==='link'&&canRetryLink(st,s));
  }
  function iceSummary(){
    let d=null;
    try{ d=mounted?.contentWindow?.__kunyuIceDiag || window.__kunyuIceDiag || null; }catch(_){}
    if(!d)return '本页未建立媒体连接';
    let role=d.role || '';
    try{ role=role || mounted?.contentWindow?.__kunyuIceRole || window.__kunyuIceRole || ''; }catch(_){}
    if(!d.peer)return `本页未建立媒体连接${role?'（'+role+'）':''}`;
    const t=d.candidate_types||{};
    const ice=d.ice_state||d.iceConnectionState||'unknown';
    if(!t.relay && !t.host && !ice)return `本页已建立媒体连接${role?'（'+role+'）':''} · 尚未收到候选`;
    return `本页已建立媒体连接${role?'（'+role+'）':''} · 候选：relay=${Number(t.relay||0)} host=${Number(t.host||0)} · ICE=${ice}`;
  }
  function devicePanel(s){
    const screen=$('localStage'),button=$('localStageButton');
    if(screen!==mounted){
      resetOpeningProbe();
      closedAt=!screen&&s.stage?.online?performance.now():null;
      clock=null;audioResumeFailed=null;mounted=screen;waitForDevice();watchDeviceCaption(screen);
      if(button){
        if(screen)$('guideDeviceTools').append(button);
        else $('program').after(button);
      }
    }
    show('guideDevice',!!screen);
    if(closedAt!==null&&(!s.stage?.online||s.stage.stale||s.stage.viewport?.visible===false||
      performance.now()-directorReportAge(s)>closedAt+200))closedAt=null;
  }
  // Check the actual same-origin player. A silent interval during a talk is
  // normal: we need a running track and advancing media clock, not a minimum
  // sound level. Neither is proof that a physical loudspeaker can be heard.
  let clock=null,audioResumeFailed=null;
  function devicePlayer(){
    try{
      const w=mounted?.contentWindow,doc=w?.document,who=w?.__kunyuViewerAudio;
      const audio=doc?.getElementById('audio'),stream=audio?.srcObject;
      if(who?.avatarOwnerMuted||who?.owner===false&&!who.override)
        return {otherOutput:true};
      const tracks=stream?.getAudioTracks?.()||[];
      const track=tracks.find(t=>t.readyState==='live'&&t.enabled&&!t.muted);
      const button=doc.getElementById('btnAudio');
      const unlock=button&&!button.disabled&&!button.hidden&&button.getClientRects().length?button:null;
      const low=w?.__kunyuLowbandEvidence?.();
      if(!track){
        if(low?.audio_connected&&low.audio_running&&low.audio_packets>0)
          return {lowband:true,audio,stream,lowbandAt:Number(low.audio_at)||0,localMuted:who?.localMuted===true};
        return {reason:!tracks.length?'还没收到本机音轨':tracks.some(t=>t.readyState==='live')?
          '本机音轨暂时无数据':'本机音轨已断开',audio,stream,unlock,lowbandSuspended:!!low?.audio_active&&!low.audio_running,
          localMuted:who?.localMuted===true};
      }
      return {audio,stream,track,unlock,localMuted:who?.localMuted===true};
    }catch(_){return null;}
  }
  function deviceAudio(report){
    const p=devicePlayer(),a=p?.audio;
    if(p?.lowband){clock=null;return p.lowbandAt>0&&Date.now()-p.lowbandAt<2400&&
      report.server_muted!==true&&report.muted===false?'':'audio';}
    if(!p?.track){clock=null;return 'audio';}
    if(!a||report.server_muted===true||report.muted!==false||p.localMuted||a.paused||a.ended||a.muted||!(a.volume>0)||
       a.readyState<2||!Number.isFinite(a.currentTime)){
      clock=null;return 'audio';
    }
    audioResumeFailed=null;
    const t=a.currentTime,now=performance.now();
    if(clock?.track!==p.track||clock.stream!==p.stream||clock.audio!==a||
       clock.id!==report.sessionid||t<clock.t){
      const sample=clock={...p,id:report.sessionid,t,at:now,moved:false};
      // Only a read; it can neither enable sound nor open the meeting.
      setTimeout(()=>{if(clock===sample)sync();},230);
      return 'measuring';
    }
    if(t>clock.t){clock.t=t;clock.at=now;clock.moved=true;}
    if(now-clock.at>2400)return 'audio';
    return clock.moved?'':'measuring';
  }
  // The native controls pause only this picture and the stage's paired
  // sound. A live, same-session source must not be reconnected to resume it.
  let resumeFailed=null;
  function pausedPicture(){
    try{
      const video=mounted.contentDocument.getElementById('video');
      if(!video?.paused||video.ended||video.readyState<2||video.videoWidth<=2||video.videoHeight<=2)return null;
      const track=video.srcObject?.getVideoTracks().find(t=>t.readyState==='live'&&t.enabled&&!t.muted);
      return track?{video,track}:null;
    }catch(_){return null;}
  }
  function deviceStatus(){
    try{return mounted?.contentWindow.ShowAgent?.status();}catch(_){return null;}
  }
  function currentDeviceReport(s,report){
    return mounted&&!document.hidden&&mounted.clientWidth>0&&mounted.clientHeight>0&&
      report?.role==='stage'&&!report.viewer&&report.page==='index.html'&&report.accepted===true&&
      report.transport==='ws'&&report.viewport?.visible===true&&
      [report.viewport.width,report.viewport.height].every(n=>Number.isFinite(n)&&n>0)&&
      Number.isSafeInteger(s.revision)&&report.applied_revision===s.revision&&
      !directorSurfaceHint(s)&&validScreen(s);
  }
  function deviceIssue(s){
    if(!mounted)return closedAt===null?'':'closed';
    const report=deviceStatus();
    if(report?.role==='viewer'||report?.viewer)return 'viewer';
    if(document.hidden||mounted.clientWidth<1||mounted.clientHeight<1||report?.viewport?.visible===false)return 'hidden';
    if(report?.role!=='stage'||report.page!=='index.html'||report.accepted!==true||report.transport!=='ws')
      return 'link';
    if(!currentDeviceReport(s,report))return 'pending';
    const avatar=s.avatar||{},video=report.video;
    if(s.program?.scene==='avatar_live'&&s.graphic?.program?.kind!=='deck'&&
       s.audio?.muted===false&&report.server_muted!==true&&!report.bigscreen&&
       avatar.conn==='connected'&&report.conn==='connected'&&avatar.sessionid&&report.sessionid===avatar.sessionid&&
       video?.paused===true&&pausedPicture()){
      clock=null;return 'paused';
    }
    if(s.program?.scene==='avatar_live'&&s.graphic?.program?.kind!=='deck'&&directorFrameFresh(s)&&
      (!avatar.sessionid||report.sessionid!==avatar.sessionid||report.conn!=='connected'||!video?.presented||
       !(video.width>2&&video.height>2&&Number.isFinite(video.last_frame_age_ms)&&
         video.last_frame_age_ms>=0&&video.last_frame_age_ms<6000)))return 'pending';
    if(s.stage?.output_local_muted===true||report.output_local_muted===true){clock=null;return 'audio';}
    if(directorFrameFresh(s)){
      if(!onAir()||s.program?.scene==='avatar_live'&&s.graphic?.program?.kind!=='deck')return deviceAudio(report);
      if(report.muted!==false)return 'audio';
    }
    return '';
  }

  function localSoundAction(s){
    const p=devicePlayer(),a=p?.audio,report=deviceStatus();
    const check=hint=>['check','核对本机声音',hint];
    if(!report||s.audio?.muted!==false||report.server_muted===true||!directorFrameFresh(s))
      return check('画面和声音状态尚未同步，请稍后再核对。');
    if(p?.unlock)return ['deviceSound','开启本机声音','画面已出现。点击开启声音，不会开始会议或切换环节。'];
    if(p?.otherOutput)return check('声音由其他页面播放。请在播放页核对，或点本机画面内的「开启声音」监听。');
    if(!a||a.ended)return check((p?.reason||'本机播放器未连接')+'。'+
      (onAir()?'请核对播放页连接。':'若未恢复，请关闭本机屏后重新打开。'));
    if(p?.localMuted||a.muted||!(a.volume>0)||report.output_local_muted||s.stage?.output_local_muted)
      return check('请在本机画面内取消静音并调高音量。');
    if(report.muted!==false)return check('还没收到本机取消静音的确认，请稍后再核对。');
    if(!p.track)return a.paused?['deviceAudioResume','继续播放声音','本机声音已暂停。继续播放不会切换环节。']:
      check((p.reason||'本机音轨暂时无数据')+'。请核对播放页连接。');
    if(a.paused)return ['deviceAudioResume','继续播放声音',audioResumeFailed===p.track?
      '声音未恢复，请允许此网站播放声音后重试。':'本机声音已暂停。继续播放不会切换环节。'];
    return check(a.readyState<2?'本机声音正在缓冲，请检查网络。':'本机声音播放进度已停止，请检查网络连接。');
  }

  function liveVoice(s,st,board){
    const unknown=mounted?'本机声音未确认':'会场声音未确认';
    const degrade=renderDegraded(s);
    const degraded=!!degrade;
    // #923：服务端已确认本句未播出音频（500/静音）时，不能显示“正在播报/会场未静音”。
    const speech=speechIssue(s,board);
    if(speech)return {label:speech.label,playing:false,captionReady:false,degraded,speechFailed:true};
    if(s.audio?.muted===true||s.stage?.output_local_muted===true||board?.hostMuted)
      return {label:'已静音',playing:false,degraded};
    let playing=false,ready=false;
    const avatar=s.avatar||{};
    // 后台大屏（最小化/被遮挡）仍是已确认的会场播报端，不能按“待确认”丢掉声音状态。
    const background=!mounted&&directorBackgroundStage(s);
    if(st.connected&&!st.lastError&&!st.continuityPending&&s.meeting?.running===true&&
      soundKnown(s)&&!directorSurfaceHint(s,background)&&validScreen(s)&&
      ['avatar_live','lower_third'].includes(s.program?.scene)){
      if(mounted){
        const report=deviceStatus();
        if(currentDeviceReport(s,report)&&avatar.conn==='connected'&&avatar.sessionid&&
          report.sessionid===avatar.sessionid&&report.conn==='connected'&&report.program_scene===s.program.scene){
          // The current receiver is fresher than the server echo. Its media
          // lifecycle can prove activity, never that a whole cue was heard.
          playing=report.speaking===true;
          ready=report.output_local_muted===false&&deviceAudio(report)==='';
        }
      }else{
        // 会场播放：avatar.speaking 与主持端 brain.speaking 必须同时为真；
        // 任一先变成 false 就立刻停止显示“正在播报”，避免没有声音仍挂着播报状态。
        playing=avatar.conn==='connected'&&!!avatar.sessionid&&avatar.speaking===true&&
          board?.speaking!==false;
        ready=true; // known mute settings, not a remote loudspeaker test
      }
    }
    const label=playing?(mounted?(ready?(degraded?'小泰正在播报（仅语音）':'小泰正在播报'):
      (degraded?'主持端正在播报（仅语音）':'主持端正在播报')):(degraded?'正在播报（仅语音）':'现场正在播报')):
      ready?(mounted?(degraded?'本机声音已就绪（仅语音）':'本机声音已就绪'):
        (degraded?'会场未静音（仅语音）':'会场未静音')):unknown;
    return {playing,label,captionReady:!!mounted&&playing&&ready,degraded};
  }

  // #923：重试本句 — 通过既有 /api/host/speak 重新播报当前环节台词（不改议程、不切画面）。
  async function retryCurrentSpeech(){
    if(full||busy||speechRetrying||document.querySelector('dialog[open]'))return;
    const st=authority(),board=agendaBoard?.guideView?.(),s=KunyuRehearsal.state||{};
    if(!st.connected||!st.writable){recovery='请先接管播控后再重试本句播报。';sync();return;}
    const issue=speechIssue(s,board);
    if(!issue){resetSpeechRetry();pending='';recovery='';sync();return;}
    const script=speechRetryScript(board,board?.cue);
    if(!script){recovery='当前环节没有可重播的台词，请核对节目单后继续。';sync();return;}
    speechRetrying=true;speechRetryAt=performance.now();recovery='';pending='';
    if(speechRetryTimer)clearTimeout(speechRetryTimer);
    speechRetryTimer=setTimeout(()=>{speechRetryTimer=0;speechRetrying=false;sync();},6000);
    sync();
    try{
      await KunyuRehearsal.post('./api/host/speak',{text:script,kind:'manual',interrupt:true,retry:true});
    }catch(err){
      resetSpeechRetry();
      recovery='重试本句失败：'+(err?.message||'请检查语音合成服务后重试。');
      sync();
    }
  }
  // #923：显式确认后才允许跳过本次失败播报，不能把“下一步”当作正常推进。
  async function continueDespiteSpeechIssue(){
    if(full||busy||speechRetrying||document.querySelector('dialog[open]'))return;
    const view=agendaBoard?.guideView?.();
    if(!view||!['advance','finish'].includes(view.action))return;
    const st=authority(),s=KunyuRehearsal.state||{};
    if(!st.connected||!st.writable||!s.meeting?.running)return;
    const finishing=view.action==='finish';
    const okay=await KunyuDialog.ask(
      finishing?'仍要结束会议？':'仍要继续下一项：'+title(view.next)+'？',
      '语音合成失败，本句未播报，当前现场无声。'+(finishing?'继续将结束会议并进入收尾。':'继续会进入下一项并尝试播报下一项台词，不会补播本句。'),
      finishing?'继续结束':'继续下一项',{cancelLabel:'先重试本句'});
    if(!okay||full||busy||speechRetrying)return;
    const now=agendaBoard?.guideView?.();
    if(!now||!['advance','finish'].includes(now.action)){recovery='环节已变化，请重新核对后再继续。';sync();return;}
    now.run?.(()=>{});
  }

  // A global "recent" entry can be ASR, a previous cue, or another screen.
  // Mirror only the current output's painted host caption, independently of
  // the planned script. This is a subtitle, not a receipt for audible words.
  function captionIdentity(s,st,board){
    if(full||document.hidden||!st.connected||st.lastError||st.continuityPending||
      s.meeting?.running!==true||!s.meeting.instance_id||!board?.cue?.id||board.wait||
      !s.avatar?.sessionid||!currentDeviceReport(s,deviceStatus()))return null;
    return JSON.stringify([s.meeting.instance_id,board.cue.id,s.avatar.sessionid,s.revision]);
  }
  const compactCaption=value=>String(value||'').replace(/\s+/g,'');
  function syncCaption(s,voice,identity){
    if(captionReceipt?.identity!==identity)captionReceipt=null;
    let line='';
    if(captionReceipt&&voice?.captionReady&&s.captions?.visible&&s.captions.mode!=='off'){
      try{
        const doc=mounted.contentDocument;
        if(!doc.body.classList.contains('captions-off')){
          line=doc.querySelector('#videoCaption.show[data-caption-source=host] #vcLine .vc-text')?.textContent?.trim()||'';
        }
      }catch(_){}
    }
    if(line&&!captionReceipt?.clip.includes(compactCaption(line)))line='';
    show('guideCaption',!!line);
    text('guideCaption',line?'本机主持字幕：'+line:'');
  }

  const separateOutput=new URLSearchParams(location.search).get('output')!=='local';
  let audienceIntent=null,heldAudience=null,audienceRetry=null,stageWindow=null;
  function focusAudience(t){
    if(!t||t.focusAttempted)return false;
    const win=t.target?.win;
    if(!win||win.closed)return false;
    t.focusAttempted=true;
    let focused=false;
    try{if(typeof win.focus==='function'){win.focus();focused=true;}}catch(_){}
    if(!focused)try{window.open('','kunyu-flow-stage')?.focus?.();}catch(_){}
    return true;
  }
  function audienceScope(t){
    const st=authority(),s=KunyuRehearsal.state||{};
    // A just-finished plan sync may replace the cue array while this click is
    // still proving the opening; the preflight below re-verifies the exact
    // plan hash, version and lease against the server before any start post.
    const samePlan=cues===t.plan||JSON.stringify(cues)===JSON.stringify(t.plan);
    return audienceIntent===t&&!full&&!mounted&&step==='ready'&&phase==='idle'&&
      performance.now()<t.until&&Date.now()<t.deadline&&selected()&&samePlan&&rundownId===t.id&&
      st.connected&&!st.lastError&&st.writable&&!st.continuityPending&&
      st.leaseId===t.lease&&st.lease?.control_run===t.run&&!s.meeting?.running&&!endingMeeting&&!meetingWorkspaceKey&&
      !rehearsalSafe()&&s.audio?.muted===false&&s.program?.scene!=='blackout'&&!needsPreparedFace()&&!window.KunyuRehearsalPlan?.unsynced();
  }
  function audienceTimeoutMessage(t){
    return (t.last||'未收到大屏回执。请确认大屏标签已打开、播放没有暂停。')+
      ' 本次未开会。处理好后点「开始会议」重试。';
  }
  function armAudienceTimer(t){
    clearTimeout(t.timer);t.timer=0;
    if(audienceIntent!==t||t.sent)return;
    t.timer=setTimeout(()=>releaseAudience(t,audienceTimeoutMessage(t)),
      Math.max(0,t.until-performance.now()));
  }
  // Preparing the opening TTS is not receipt discovery: pause both the
  // timeout and the click deadline, then resume with the remaining budget.
  function pauseAudienceDeadline(t){
    if(!t)return null;
    clearTimeout(t.timer);t.timer=0;
    const at=performance.now(),date=Date.now();
    return ()=>{
      if(audienceIntent!==t||t.sent)return;
      t.until+=performance.now()-at;
      t.deadline+=Date.now()-date;
      armAudienceTimer(t);
    };
  }
  function sameAudienceClock(a,b){
    if(a===b)return true;
    return !!a&&!!b&&a.stream===b.stream&&a.track===b.track&&a.audio===b.audio&&a.sid===b.sid;
  }
  // A long opening prewarm can outlive the receiver clock's freshness window.
  // Accept a fresh clock only for the exact same media objects and receiver.
  function remoteStageHealthy(s){
    return !!(s?.stage?.online&&s.stage.connected===true&&!s.stage.stale&&
      ['index','index.html','/'].includes(s.stage.page)&&
      validScreen(s)&&!directorSurfaceHint(s,true,false));
  }
  async function reconfirmAudienceReceipt(intent){
    const deadline=performance.now()+Math.min(4000,Math.max(0,intent.until-performance.now()));
    while(audienceScope(intent)&&performance.now()<deadline){
      await KunyuRehearsal.freshState().catch(()=>{});
      if(!audienceScope(intent))break;
      if(intent.remote){
        if(remoteStageHealthy(KunyuRehearsal.state||{}))return true;
        await window.KunyuAudienceOpening.wait(160);
        continue;
      }
      const r=window.KunyuAudienceOpening.read(intent.target,KunyuRehearsal.state||{});
      if(r.ok&&r.receiver===intent.receiver&&!!r.webrtc===!!intent.webrtc&&!!r.lowband===!!intent.lowband&&
         sameAudienceClock(intent.receipt,r.clock)){
        intent.receipt=r.clock;
        return true;
      }
      await window.KunyuAudienceOpening.wait(160);
    }
    return false;
  }
  function releaseAudience(t,message){
    if(audienceIntent!==t)return;
    clearTimeout(t.timer);audienceIntent=null;
    if(!t.sent){
      abortPrewarm('opening');
      audienceRetry=t.plan;availability=null;busy=false;pending='';recovery=message||'';sync();
    }
  }
  window.addEventListener('pagehide',()=>{const t=audienceIntent;if(t)releaseAudience(t,'本次开场已取消，请重新开始。');});
  function audienceReceipt(t,s){
    if(!audienceScope(t))return false;
    if(t.remote)return remoteStageHealthy(s);
    const r=window.KunyuAudienceOpening.read(t.target,s);
    return r.ok&&t.receipt===r.clock&&t.receiver===r.receiver;
  }
  function stageAudienceUrl(){
    const url=new URL('./index.html',location.href);
    url.searchParams.set('show_control','1');
    if(rundownId)url.searchParams.set('rundown_id',rundownId);
    return url.href;
  }
  function openAudienceFullscreen(event){
    if(event)event.preventDefault();
    const href=stageAudienceUrl();
    let target;
    try{
      const w=Math.max(800,Number(screen.availWidth)||1280),h=Math.max(600,Number(screen.availHeight)||800);
      // Reuse an existing stage window without navigating it: window.open(href,name)
      // reloaded a stage that was already playing, dropping the digital human to
      // the standby cover until it reconnected.
      const existing=(stageWindow&&!stageWindow.closed)?stageWindow:(window.KunyuAudienceOpening?.find?.(rundownId||'')||null);
      target=window.KunyuAudienceOpening.take(href,rundownId||'',existing,'popup=yes,width='+w+',height='+h+',left=0,top=0');
    }catch(err){scriptNotice(err?.message||'浏览器拦住了大屏，请允许本站弹窗后再点。');return;}
    const win=target.win;
    stageWindow=win;
    if(rundownId&&target.plan===rundownId)heldAudience=target;
    if(phase==='idle'&&authority().writable)void prewarmLine('opening',playable()[0]?.content);
    recovery='';pending='';resetOpeningProbe();sync();
    try{win.focus?.();}catch(_){}
    let tries=0;
    const timer=setInterval(()=>{
      tries++;
      try{
        if(win.closed){clearInterval(timer);return;}
        const doc=win.document;
        if(doc?.readyState==='complete'){
          clearInterval(timer);
          const el=doc.documentElement;
          if(el&&!doc.fullscreenElement&&typeof el.requestFullscreen==='function'){
            try{const p=el.requestFullscreen({navigationUI:'hide'});if(p?.catch)p.catch(()=>{});}catch(_){}
          }
        }
      }catch(_){clearInterval(timer);}
      if(tries>25)clearInterval(timer);
    },150);
  }
  // The start click is a trusted gesture for the console; use it to resume a
  // paused stage #audio as well. Reloaded/reconnected stage pages can otherwise
  // sit paused on the browser autoplay policy until the operator clicks that
  // tab, and the pre-opening receipt would keep rejecting every retry.
  function liveStageWindow(){
    try{if(stageWindow&&!stageWindow.closed)return stageWindow}catch(_){}
    try{const w=heldAudience?.target?.win;if(w&&!w.closed)return w}catch(_){}
    try{
      const w=window.KunyuAudienceOpening?.find?.(rundownId);
      if(w&&!w.closed){stageWindow=w;return w;}
    }catch(_){}
    return null;
  }
  function resumeLiveStageAudio(){
    const win=liveStageWindow();
    if(!win)return false;
    tryResumeStageAudio({win});
    return true;
  }
  function stageAudioPaused(win){
    try{
      const audio=win?.document?.getElementById('audio');
      return !!audio&&!!audio.srcObject&&audio.paused&&!audio.ended;
    }catch(_){return false}
  }
  function tryResumeStageAudio(target){
    const win=target?.win;
    if(!win||win.closed)return;
    try{
      const doc=win.document;
      const audio=doc?.getElementById('audio');
      const who=win.__kunyuViewerAudio||{};
      const localIssue=who.avatarOwnerMuted||who.localMuted||
        (who.owner===false&&!who.override)||
        (audio&&(audio.muted||!(audio.volume>0)));
      if(localIssue&&typeof win.enableAudio==='function'){win.enableAudio(true);return;}
      if(typeof win.kunyuResumeStageAudio==='function'){win.kunyuResumeStageAudio();return;}
      if(audio&&audio.paused&&typeof win.enableAudio==='function')win.enableAudio(true);
    }catch(_){/* cross-origin or still loading; read() reports the real state */}
  }
  async function beginRemoteStage(st){
    const duration=14000,t=audienceIntent={remote:true,target:null,id:rundownId,plan:cues,lease:st.leaseId,run:st.lease?.control_run,
      until:performance.now()+duration,deadline:Date.now()+duration};
    const timeout=()=>releaseAudience(t,audienceTimeoutMessage(t));
    t.timer=setTimeout(timeout,duration);
    void prewarmLine('opening',playable()[0]?.content);
    busy=true;recovery='';pending='正在确认观众大屏状态…';sync();
    try{
      let lastRead=-Infinity;
      while(audienceScope(t)){
        if(performance.now()-lastRead>=950){
          await KunyuRehearsal.freshState();lastRead=performance.now();if(!audienceScope(t))break;
        }
        const s=KunyuRehearsal.state||{};
        const online=!!(s.stage?.online&&s.stage?.connected===true&&!s.stage?.stale&&['index','index.html','/'].includes(s.stage?.page));
        if(!online)throw Error('观众大屏已离线，请先确认大屏页面在线后再开始。');
        const surface=directorSurfaceHint(s,true,false);
        if(!surface&&validScreen(s)&&(s.stage?.mode==='lowband'||directorFrameFresh(s)||s.stage?.connected)){
          if(loading){await window.KunyuAudienceOpening.wait(120);continue;}
          await capability();
          if(!audienceScope(t))break;
          if(!availability&&['stage_unready','no_frame_source'].includes(availabilityReason)){
            t.last='正在等待服务器确认大屏画面与声音…';pending=t.last;sync();
            await window.KunyuAudienceOpening.wait(700);continue;
          }
          if(!availability){
            const why=({no_frame_source:'没有主持人画面，待机图不能开会。请恢复大屏连接。',
              stage_unready:'节目播放通道还没就绪。请检查大屏画面和声音。',
              first_cue:firstCueMessage(),
              voice_restricted:'本场音色不能用于正式主持，请在主持设置中更换。',
              voice_unverified:'开场服务还不能确认本场音色，请检查主持设置。',
              voice_service_unavailable:TTS_UNAVAILABLE_COPY,
              host_changed:'当前主持人或音色与节目单不同，请核对主持设置。',
              plan_changed:'节目单已更新，请核对本场版本。',
              meeting_changed:'可能已有会议在进行，请先核对当前会议。',
              lease_changed:'编导权限已转交，请核对当前控制人。',
              transport:'没有收到开场服务回复，请检查网络。',
              deadline:'开场服务检查超时，请检查网络。'})[availabilityReason]||
              '大屏或开场服务尚未确认。请核对大屏后重试。';
            throw Error(why+' 本次未开会。');
          }
          if(!audienceReceipt(t,KunyuRehearsal.state||{}))
            throw Error('大屏播放状态已变化，本次未开会。请检查大屏画面和声音。');
          await start(t);return;
        }
        const entry=directorStageEntry(authority(),s,true,false);
        const mediaAction=entry.prepare?'avatar_start':entry.reconnect?'avatar_reconnect':'';
        if(mediaAction&&!t.mediaAction&&!surface&&window.KunyuDirectorMediaBusy?.()===false){
          const valid=now=>window.KunyuDirectorMediaBusy?.()===false&&audienceScope(t)&&!directorSurfaceHint(now,true,false)&&
            now.stage?.output_local_muted!==true&&!!(mediaAction==='avatar_start'?directorStageEntry(authority(),now,true,false).prepare:directorStageEntry(authority(),now,true,false).reconnect);
          if(valid(s)){
            t.mediaAction=mediaAction;
            pending=mediaAction==='avatar_start'?'正在连接小泰…':'正在恢复大屏实时连接…';sync();
            await checkedOutput(mediaAction,{},s,t.lease,valid);
          }
          if(!audienceScope(t))break;
        }
        t.last=surface?surface+'。请检查观众大屏和网络连接。':'正在等待观众大屏准备就绪…';
        pending=t.last;sync();
        await window.KunyuAudienceOpening.wait(260);
      }
      if(audienceIntent===t){
        if(performance.now()>=t.until||Date.now()>=t.deadline)timeout();
        else throw Error('节目单、控制权或开场条件已变，本次未开会。请核对后重试。');
      }
    }catch(e){releaseAudience(t,e.message||'未收到大屏回应，本次未开会。');}
  }
  async function beginAudience(event){
    if(busy||!event.isTrusted||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey||active!=='audienceStart'||openGuard)return;
    const hadWindow=!!stageWindow;
    if(stageWindow?.closed)stageWindow=null;
    const live=KunyuRehearsal.state||{};
    const serverStageOnline=!!(live.stage?.online&&!live.stage?.stale&&
      ['index','index.html','/'].includes(live.stage?.page));
    // An independent big screen proves it is really connected (WS attached):
    // only then skip the window/popup and drive it remotely. A stage that only
    // reports `online` keeps the legacy adopt/open-window path below.
    const independentStage=serverStageOnline&&live.stage?.connected===true;
    if(hadWindow&&!stageWindow&&!independentStage){sync();openStageDialog();return;}
    const existingStage=stageWindow||(window.KunyuAudienceOpening?.find?.(rundownId)||null);
    if(existingStage)stageWindow=existingStage;
    if(!existingStage&&!serverStageOnline){sync();openStageDialog();return;}
    // When an audience stage is already online independently (another monitor,
    // projection PC, or separately opened homepage tab), start directly via
    // server verification without opening a duplicate window or stealing focus.
    if(!existingStage&&independentStage)return beginRemoteStage(authority());
    let target;
    try{target=window.KunyuAudienceOpening.take($('rbStageOpen').href,rundownId,existingStage||null);}
    catch(e){audienceRetry=cues;recovery=e.message;sync();return;}
    // Do not latch stageWindow until the audience actually opens: latching an
    // adopted legacy window would make the next click after it closes hit the
    // hadWindow reopen dialog instead of opening a fresh stage.
    // The user's click authorizes just this rundown, lease, window and short deadline.
    const st=authority(),duration=14000,t=audienceIntent={target,id:rundownId,plan:cues,lease:st.leaseId,run:st.lease?.control_run,
      until:performance.now()+duration,deadline:Date.now()+duration};
    const timeout=()=>releaseAudience(t,audienceTimeoutMessage(t));
    t.timer=setTimeout(timeout,duration);
    tryResumeStageAudio(target);
    void prewarmLine('opening',playable()[0]?.content);
    // Stay on the Director Console by default: a healthy background stage tab
    // starts directly via its background receipt without yanking focus away.
    // Focus the stage tab only as a last-resort fallback if it genuinely stalls.
    busy=true;recovery='';pending='正在确认观众大屏状态…';sync();
    let replacedViewer=false;
    try{
      let lastRead=-Infinity;
      while(audienceScope(t)){
        // The operator stays on the Director Console while the audience tab runs.
        if(performance.now()-lastRead>=950){
          await KunyuRehearsal.freshState();lastRead=performance.now();if(!audienceScope(t))break;
        }
        const s=KunyuRehearsal.state||{},r=window.KunyuAudienceOpening.read(target,s);
        if(r.fatal&&!replacedViewer&&/旁观屏/.test(r.reason||'')){
          // Another stage tab already holds the primary slot, turning our opened
          // window into a read-only viewer. If the primary stage is already live
          // and healthy on another tab/screen, close the duplicate viewer instead
          // of spawning a third tab and yanking focus.
          replacedViewer=true;
          const oldWin=target.win;
          if(s.stage?.online&&!s.stage?.stale&&s.stage?.connected&&directorFrameFresh(s)){
            try{if(oldWin&&!oldWin.closed&&oldWin.opener===window)oldWin.close();}catch(_){}
            stageWindow=null;
            throw Error('检测到已有观众大屏在播放，请从原大屏页面进入编导台，或关闭多余大屏标签后重试。');
          }
          try{
            target=window.KunyuAudienceOpening.take($('rbStageOpen').href,rundownId,null,'',
              'kunyu-flow-stage-'+Date.now().toString(36));
            t.target=target;stageWindow=target.win;
            try{if(oldWin&&!oldWin.closed)oldWin.close();}catch(_){}
            pending='正在重新连接本场大屏…';sync();
            await window.KunyuAudienceOpening.wait(220);
            continue;
          }catch(e){throw Error(e.message||r.reason);}
        }
        if(r.fatal)throw Error(r.reason);
        const surface=directorSurfaceHint(s,!!(r.receiver||r.background),!r.background);
        if(r.ok&&!surface&&validScreen(s)&&(r.receiver||r.webrtc||r.lowband||directorFrameFresh(s))){
          if(!t.receipt)t.receipt=r.clock;
          if(t.receipt!==r.clock)throw Error('大屏播放源已更换，未开会。');
          t.webrtc=r.webrtc;t.lowband=r.lowband;
          t.receiver=r.receiver;t.foreground=!r.background;t.background=!!r.background;
          if(r.receiver)target.win.ShowAgent?.reportOpening?.();
          await capability();
          if(!audienceScope(t))break;
          const observed=window.KunyuAudienceOpening.read(target,KunyuRehearsal.state||{});
          if(!observed.ok&&observed.reason)throw Error(observed.reason+' 本次未开会。');
          // The browser can start decoding before the first matching server
          // heartbeat. Retry only the read within the original click deadline.
          if(!availability&&['stage_unready','no_frame_source'].includes(availabilityReason)){
            t.last='正在等待服务器确认这个大屏的实际播放。';pending=t.last;sync();
            await window.KunyuAudienceOpening.wait(700);continue;
          }
          if(!availability){
            const why=({no_frame_source:'没有主持人画面，待机图不能开会。请恢复大屏连接。',
              stage_unready:'节目播放通道还没就绪。请检查大屏画面和声音。',
              first_cue:firstCueMessage(),
              voice_restricted:'本场音色不能用于正式主持，请在主持设置中更换。',
              voice_unverified:'开场服务还不能确认本场音色，请检查主持设置。',
              voice_service_unavailable:TTS_UNAVAILABLE_COPY,
              host_changed:'当前主持人或音色与节目单不同，请核对主持设置。',
              plan_changed:'节目单已更新，请核对本场版本。',
              meeting_changed:'可能已有会议在进行，请先核对当前会议。',
              lease_changed:'编导权限已转交，请核对当前控制人。',
              transport:'没有收到开场服务回复，请检查网络。',
              deadline:'开场服务检查超时，请检查网络。'})[availabilityReason]||
              '大屏或开场服务尚未确认。请核对大屏后重试。';
            throw Error(why+' 本次未开会。');
          }
          if(!audienceReceipt(t,KunyuRehearsal.state||{}))
            throw Error('大屏播放状态已变化，本次未开会。请检查大屏画面和声音。');
          await start(t);return;
        }
        if(r.background_stalled&&focusAudience(t)){
          // Only wake a genuinely stalled hidden tab once so it can produce a
          // foreground receipt; never steal focus when background playback is healthy.
          await window.KunyuAudienceOpening.wait(60);
          if(!audienceScope(t))break;
          continue;
        }
        const mediaAction=r.prepare?'avatar_start':r.reconnect?'avatar_reconnect':'';
        if(mediaAction&&!t.mediaAction&&!surface&&window.KunyuDirectorMediaBusy?.()===false){
          // One media-only action per opening gesture, never after its deadline.
          // Recheck this exact, visible target at command dispatch.
          const valid=now=>{
            if(window.KunyuDirectorMediaBusy?.()!==false||!audienceScope(t)||directorSurfaceHint(now,!!r.background,!r.background)||
               now.stage?.output_local_muted===true)return false;
            const targetReport=window.KunyuAudienceOpening.read(target,now);
            const entry=directorStageEntry(authority(),now,!!targetReport.background,!targetReport.background);
            return mediaAction==='avatar_start'?targetReport.prepare===true&&entry.prepare:
              targetReport.reconnect===true&&entry.reconnect;
          };
          if(valid(s)){
            t.mediaAction=mediaAction;
            pending=mediaAction==='avatar_start'?'正在连接小泰…':'正在恢复大屏实时连接…';sync();
            await checkedOutput(mediaAction,{},s,t.lease,valid);
          }
          if(!audienceScope(t))break;
        }
        if(!r.ok&&/大屏声音尚未播放/.test(r.reason||'')&&
           (!t.audioRetryAt||performance.now()-t.audioRetryAt>=1200)){
          t.audioRetryAt=performance.now();
          tryResumeStageAudio(target);
        }
        t.last=r.reason||(surface?surface+'。请检查观众大屏和网络连接。':
          '还没有本场主持人画面的确认回执，请检查观众大屏。');pending=t.last;sync();
        await window.KunyuAudienceOpening.wait(220);
      }
      if(audienceIntent===t){
        if(performance.now()>=t.until||Date.now()>=t.deadline)timeout();
        else throw Error('节目单、控制权或开场条件已变，本次未开会。请核对后重试。');
      }
    }catch(e){releaseAudience(t,e.message||'未收到大屏回应，本次未开会。');}
  }
  function proof(st,s){
    const anchor=document.querySelector('#list [data-v=hostlink]');
    if(compactUnconfirmed()||!selected()||phase!=='idle'||meetingWorkspaceKey||endingMeeting||s.meeting?.running||!st.connected||
      st.lastError||!st.writable||!st.leaseId||st.continuityPending||rehearsalSafe()||
      s.audio?.muted||s.stage?.output_local_muted===true||s.program?.scene==='blackout'||
      (audienceIntent?!audienceReceipt(audienceIntent,s):deviceIssue(s))||
      directorSurfaceHint(s,!!(audienceIntent?.remote||audienceIntent?.receiver||audienceIntent?.lowband||audienceIntent?.background),audienceIntent?.foreground===true)||!validScreen(s)||!soundKnown(s)||
      (!audienceIntent?.remote&&!audienceIntent?.receiver&&!audienceIntent?.webrtc&&!audienceIntent?.lowband&&!audienceIntent?.background&&!directorFrameFresh(s))||needsPreparedFace()||
      window.KunyuDirectorMeetingReturn?.initialSettled===false||window.KunyuRehearsalPlan?.unsynced()||
      !anchor?.hasAttribute('href')||anchor.getAttribute('aria-disabled')==='true')return null;
    const params=new URL(anchor.href,location.href).searchParams;
    const hash=params.get('plan_sha256'),actor=KunyuRehearsal.openingActor?.();
    if(!actor)return null;
    if(params.get('rundown_id')!==rundownId||!/^[0-9a-f]{64}$/.test(hash||'')||params.has('meeting_key'))return null;
    return {rundown_id:rundownId,plan_sha256:hash,lease_id:st.leaseId,expected_revision:s.revision,actor};
  }
  function same(a,b){return !!a&&!!b&&Object.keys(a).every(k=>a[k]===b[k]);}
  function firstCueMessage(){
    const map={
      empty_script:'第一项台词为空，请先填写开场台词后再开始。',
      not_fixed:'请先将第一项设为「固定开场」类型。',
      has_deck:'请先移除第一项挂的资料/PPT，再开始会议。',
      no_active_cue:'没有启用的环节（时长全为 0），请先设置第一项时长。',
      binding_mismatch:'请先核对当前播出画面与本场第一项是否一致。'
    };
    if(map[availabilityDetail])return map[availabilityDetail];
    const first=playable()[0];
    if(!first)return map.no_active_cue;
    if(first.kind!=='fixed')return map.not_fixed;
    if(first.deck)return map.has_deck;
    if(!String(first.content||'').trim())return map.empty_script;
    return '请核对第一项的内容和物料。';
  }
  function resetOpeningProbe(){
    clearTimeout(autoOpeningTimer);autoOpeningTimer=0;autoOpening=null;
    availability=null;availabilityReason='';availabilityDetail='';openingCheckIssue='';
  }
  async function capability(attempt=null){
    const expected=proof(authority(),KunyuRehearsal.state||{});
    const current=()=>!attempt||checkingOpening(attempt);
    const screen=mounted,probe=autoOpening;
    const sameProof=()=>!full&&step==='ready'&&screen===mounted&&probe===autoOpening&&
      same(expected,proof(authority(),KunyuRehearsal.state||{}));
    if(!expected||!current()||loading)return;
    loading=true;
    availability=null;availabilityReason='';availabilityDetail='';
    const token=window.KunyuControlToken?.get()||'';
    const headers=token?{'X-Control-Token':token}:{};
    const get=async (url,auth=headers)=>{
      const timeout=AbortSignal.timeout(3500);
      const signal=attempt&&AbortSignal.any?AbortSignal.any([attempt.abort.signal,timeout]):timeout;
      const response=await fetch(url,{headers:auth,cache:'no-store',redirect:'error',signal});
      if(!response.ok)throw Object.assign(Error('开场未确认'),{openingReason:
        response.status===401||response.status===403?'auth':
        response.status===404||response.status===405?'unsupported':
        response.status===429?'busy':'transport'});
      return response.json();
    };
    try{
      const wanted=new URLSearchParams({rundown_id:expected.rundown_id});
      const record=(await get('./api/show/rehearsal-plan?'+wanted))?.plan;
      if(!current()||!sameProof())return;
      if(!record||record.rundown_id!==expected.rundown_id||record.meeting_key!==''||
         !Number.isSafeInteger(record.version)||record.version<1||!Array.isArray(record.plan?.cues)){
        availabilityReason='plan_changed';return;
      }
      const linkHash=async plan=>new URL(await KunyuHostRundown.link(expected.rundown_id,plan),location.href).searchParams.get('plan_sha256');
      const normalized={...record.plan,cues:record.plan.cues.map(c=>({topic:'',question:'',backupQuestion:'',...c}))};
      // Old plans may omit only those three editor defaults. Verify their full
      // content after filling defaults, but retain the original stored digest.
      const normalHash=await linkHash(normalized);
      if(!current()||!sameProof())return;
      if(normalHash!==expected.plan_sha256){availabilityReason='plan_changed';return;}
      const storedHash=await linkHash(record.plan);
      if(!current()||!sameProof())return;
      const query=new URLSearchParams({rundown_id:expected.rundown_id,plan_sha256:storedHash,plan_version:String(record.version)});
      const receiver=audienceIntent?.receiver||'';
      const data=(await get(api+'?'+query,{...headers,'X-Show-Lease':expected.lease_id,
        'X-Show-Actor':encodeURIComponent(expected.actor),...(receiver?{'X-Show-Opening-Receiver':receiver}:{})}))?.data;
      if(!current()||!sameProof())return;
      availabilityReason=data?.reason||'';
      availabilityDetail=data?.detail||'';
      if(receiver&&data?.ready===true&&(data.opening_receiver!==receiver||data.reason==='lowband_stage_ok')){availabilityReason='stage_unready';return;}
      if(data?.supported===true&&data.ready===true&&data.expected_revision===expected.expected_revision&&typeof data.start_token==='string'&&data.start_token&&
        Array.isArray(data.capture)&&data.capture.includes('none'))
        availability={...expected,capture:data.capture,preferred:data.preferred_capture,
          start_token:data.start_token,attempt_id:data.attempt_id||'',plan_version:record.version,storedHash};
    }catch(error){
      if(current()&&sameProof())
        availabilityReason=error.openingReason||(error.name==='TimeoutError'?'deadline':'transport');
    }finally{loading=false;sync();}
  }
  // Read once when the actual programme, lease and display are ready, then
  // allow one brief retry if the server is still receiving a stage ACK.
  // A successful read only offers Start; it never opens a dialog or posts.
  function openingProbe(expected){
    if(!same(expected,autoOpening?.proof)||autoOpening.screen!==mounted){
      clearTimeout(autoOpeningTimer);autoOpeningTimer=0;
      autoOpening={proof:expected,screen:mounted,tries:0,retryAt:0};
      availabilityReason='';availabilityDetail='';openingCheckIssue='';
    }
    const auto=autoOpening;
    if(loading)return true;
    if(openingCheck||openingCheckIssue||busy||document.hidden)return false;
    const retry=auto.tries===1&&['stage_unready','busy'].includes(availabilityReason);
    if(auto.tries&&!retry)return false;
    const wait=retry?auto.retryAt-performance.now():0;
    if(wait>0){
      if(!autoOpeningTimer)autoOpeningTimer=setTimeout(()=>{
        autoOpeningTimer=0;if(auto===autoOpening&&!document.hidden)sync();
      },wait+20);
    }else{
      auto.tries++;auto.retryAt=performance.now()+1000;
      void capability();
    }
    return true;
  }
  function resetAcquireFailure(){
    acquireFailures=0;acquireBlocked=false;acquireRetryAt=0;
  }
  function noteAcquireFailure(err){
    if(err?.code==='lease_held'){recovery='';return;}
    if(/上一条命令|还在路上/.test(err?.message||''))return;
    recovery=err?.message||'接管失败，请重试。';
    if(err?.status===401||err?.status===403){acquireBlocked=true;return;}
    acquireFailures++;
    acquireRetryAt=performance.now()+Math.min(30000,3000*2**Math.max(0,acquireFailures-1));
  }
  function scheduleAutoAcquire(){
    if(acquireTimer||full||busy||acquireBusy||openGuard||document.hidden||explicitBlocked()||foreignLiveMeeting())return;
    if(!KunyuRehearsal?.enabled||typeof KunyuRehearsal.acquire!=='function')return;
    const st=authority();
    if(!st.connected||st.lastError||st.continuityPending||st.writable||st.lease)return;
    if(acquireBlocked||acquireFailures>=ACQUIRE_RETRY_LIMIT)return;
    if(performance.now()<acquireRetryAt)return;
    acquireTimer=setTimeout(()=>{
      acquireTimer=0;
      if(full||busy||acquireBusy||openGuard||document.hidden||explicitBlocked()||foreignLiveMeeting())return;
      const now=authority(),s=KunyuRehearsal.state||{};
      if(!now.connected||now.lastError||now.continuityPending||now.writable||now.lease)return;
      if(window.KunyuDirectorMeetingReturn?.initialSettled===false||endingMeeting||rehearsalSafe()||phase==='ended')return;
      if(acquireBlocked||acquireFailures>=ACQUIRE_RETRY_LIMIT||performance.now()<acquireRetryAt)return;
      acquireBusy=true;
      KunyuRehearsal.acquire().then(async()=>{
        resetAcquireFailure();recovery='';
        // 自动拿到租约同样进入受控状态：舞台已在线且媒体未连时立即写连接意图。
        if(typeof window.KunyuDirectorConnectAvatar==='function'){
          try{await window.KunyuDirectorConnectAvatar()}catch(_){/* 连接失败保留待核对 */}
        }
      })
        .catch(err=>noteAcquireFailure(err))
        .finally(()=>{acquireBusy=false;sync();});
    },120);
  }
  function scheduleAutoVerify(){
    if(syncTimer||syncBusy||full||busy||openGuard||loading||openingCheck||document.hidden)return;
    const now=performance.now();
    if(now<syncAt)return;
    syncAt=now+1500;
    syncTimer=setTimeout(async()=>{
      syncTimer=0;
      if(full||busy||syncBusy||document.hidden)return;
      syncBusy=true;
      try{
        await readOnly();
        if(phase==='unknown'&&agendaBoard?.refresh)await agendaBoard.refresh();
      }catch(_){}
      finally{syncBusy=false;sync();}
    },30);
  }
  function scheduleAudienceProof(delay){
    if(proofTimer||proofBusy||full||busy||document.hidden||!heldAudience)return;
    proofTimer=setTimeout(()=>{
      proofTimer=0;
      if(full||document.hidden||!heldAudience)return;
      Promise.resolve(KunyuRehearsal.freshState?.()).catch(()=>{}).finally(()=>sync());
    },delay);
  }
  async function fixAudienceProof(event){
    if(!event.isTrusted||busy||proofBusy||!heldAudience||document.hidden)return;
    const st=authority(),s=KunyuRehearsal.state||{};
    if(!st.connected||st.lastError||!st.writable||!st.leaseId||rehearsalSafe()){sync();return;}
    const lease=st.leaseId,run=st.lease?.control_run,plan=cues,id=rundownId,instance=s.meeting?.instance_id;
    let target=heldAudience;
    const still=()=>{
      const now=authority(),live=KunyuRehearsal.state||{};
      return !full&&now.connected&&!now.lastError&&now.writable&&now.leaseId===lease&&
        now.lease?.control_run===run&&live.meeting?.running===true&&live.meeting?.instance_id===instance&&
        cues===plan&&rundownId===id&&heldAudience===target&&!rehearsalSafe()&&
        live.audio?.muted!==true&&live.program?.scene!=='blackout';
    };
    busy=true;proofBusy=true;clearTimeout(proofTimer);proofTimer=0;
    pending='正在打开观众大屏…';recovery='';sync();
    let last='',confirmed=false;
    try{
      target=window.KunyuAudienceOpening.take($('rbStageOpen').href,rundownId);
      heldAudience=target;
      try{target.win.focus?.();}catch(_){}
      const deadline=performance.now()+14000;
      while(still()&&performance.now()<deadline){
        await KunyuRehearsal.freshState().catch(()=>null);
        if(!still())break;
        const current=KunyuRehearsal.state||{};
        const receiver=window.KunyuAudienceOpening.read(target,current);
        if(receiver.ok){pending='';recovery='';confirmed=true;break;}
        last=plainAudience(receiver.reason||'观众大屏尚未确认。');
        pending=last;sync();
        await window.KunyuAudienceOpening.wait(220);
      }
      if(!confirmed){
        if(rehearsalSafe())recovery='已切安全画面，未切换环节。';
        else if(!still())recovery='控制权或会议状态已改变，未切换环节。';
        else if(performance.now()>=deadline)recovery=last||'观众大屏尚未确认，未切换环节。';
      }
    }catch(err){
      recovery=displayCopy(err?.message||'大屏未打开，未切换环节。');
    }finally{
      proofBusy=false;busy=false;
      if(!confirmed)pending='';
      sync();
    }
  }
  function gap(s,st,mode){
    if(!st.connected||st.lastError||st.continuityPending||phase==='unknown'||
      window.KunyuDirectorMeetingReturn?.initialSettled===false){
      const transient=st.connected&&!st.lastError&&!st.continuityPending&&
        window.KunyuDirectorMeetingReturn?.initialSettled!==false;
      if(transient)scheduleAutoVerify();
      return [transient?'syncing':'continue',mode==='live'?'继续':'开始会议',
        transient?'正在确认现场…':'暂时无法确认现场情况。'];
    }
    if(!st.writable){
      if(st.lease)return ['leaseTakeover','接管播控','另一位编导正在控制'];
      if(acquireBlocked||acquireFailures>0)
        return ['rbAcquire','接管播控',recovery||'接管失败，请重试。'];
      scheduleAutoAcquire();
      return ['acquiring',mode==='live'?'继续':'开始会议','正在接管播控…'];
    }
    if(rehearsalSafe())return ['panic','恢复播出','现场已切安全画面并静音。'];
    const issue=deviceIssue(s);
    if(issue==='closed')return ['check','核对大屏状态','本机屏已关闭，正在核对是否有其他大屏。'];
    if(issue==='hidden')return ['check','刷新画面状态','本页画面不可见。请保持本页在前台，再刷新状态。'];
    if(issue==='viewer'){
      if(canRetryDevice(st,s))return ['deviceRetry','重连本机画面','本页目前只能观看。其他大屏已离线，可重新连接本页。'];
      return ['check','刷新大屏状态','本机只在观看，不会接管其他大屏。请核对已连接的大屏。'];
    }
    if(issue==='link'){
      if(performance.now()-deviceAt<5000)return ['wait','正在连接播控…','待机图片不代表主持人已连接。'];
      const ice=iceSummary();
      const hint='本页已打开，但播控未连接'+(ice?`（${ice}）`:'')+'。若重试仍失败，请从已授权的站点入口进入。';
      return canRetryLink(st,s)?['deviceRetry','重连本机画面',hint]:['check','刷新播控状态',hint];
    }
    if(issue==='pending')return ['check','刷新画面状态','播控已连接，尚未收到本页画面确认。'];
    if(issue==='paused')return ['deviceResume','继续播放',resumeFailed===pausedPicture()?.track?
      '播放未恢复，请重试。':'本机画面和声音已暂停。继续播放不会切换环节。'];
    if(issue==='measuring')return ['wait','正在核对本机声音…',''];
    if(issue==='audio'&&!s.audio?.muted){
      // 会中本机音轨缺失/待机只作提示，绝不能锁死「下一步」；会前仍要求声音证据。
      if(mode!=='live')return localSoundAction(s);
    }
    if(s.stage?.output_local_muted===true)return ['check','刷新大屏声音状态','请在投屏设备上开启声音。'];
    if(s.audio?.muted)return mounted?['sound','恢复播出声音','播出已静音。']:['sound','恢复大屏声音','大屏已静音。'];
    if(s.program?.scene==='blackout')return mounted?['black','恢复播出画面','播出画面已关闭。']:['black','恢复大屏画面','大屏画面已关闭。'];
    const entry=directorStageEntry(st,s);
    const background=onAir()&&!mounted&&directorBackgroundStage(s);
    if(entry.open&&!background){
      if(s.stage?.viewport?.visible===false&&s.stage.online&&!s.stage.stale)
        return ['check','刷新大屏状态','大屏在后台，正在核对播控连接和声音。'];
      if(performance.now()<stageOpenUntil)
        return ['check','核对大屏状态','大屏页已打开，正在等待连接和播放确认。'];
      if($('localStageButton')&&!$('localStageButton').hidden)
        return ['device','在本页打开画面','只打开画面，不会开会。'];
      return $('rbStageOpen')?.hidden?['check','刷新大屏状态','请检查投屏设备的连接。']:
        ['rbStageOpen','打开大屏','保持大屏窗口打开即可。'];
    }
    if(onAir()){
      // Title cards and slides do not require a live avatar stream mid-meeting.
      if(directorSurfaceHint(s,background)||!validScreen(s))return ['check','刷新大屏状态','正在等大屏确认当前画面。'];
      if(mode!=='live'){
        if(s.program?.scene==='avatar_live'&&s.graphic?.program?.kind!=='deck'&&!soundKnown(s))
          return mounted?['check','核对本机声音','还没收到本机声音状态。']:['check','刷新大屏声音状态','还没收到声音状态，请核对大屏。'];
        if(!background&&s.program?.scene==='avatar_live'&&s.graphic?.program?.kind!=='deck'&&!directorFrameFresh(s)){
          if(entry.reconnect&&!$('rbReconnect')?.hidden)return ['rbReconnect','重新连接画面','未收到主持人画面，暂不推进。'];
          return ['check','核对主持人画面',mounted?'未收到新画面，请核对本机连接。':'未收到新画面，请检查大屏连接。'];
        }
      }
      return null;
    }
    if(needsPreparedFace())return ['blocked',mode==='ready'?'开始会议':'继续','本场主持人画面尚未确认，请先连接或恢复直播大屏画面。'];
    if(entry.prepare)return ['rbConnect','连接主持人画面',mounted?'本页已就绪，连接后可见主持人。':'大屏已打开，还需连接主持人画面。'];
    if(entry.reconnect)return ['rbReconnect','重新连接画面','没有收到画面，请重连后再继续。'];
    if(directorSurfaceHint(s)||!validScreen(s)||!directorFrameFresh(s))return ['check',mounted?'核对本机画面':'刷新大屏状态','还没确认出画。'];
    if(!soundKnown(s))return mounted?['check','核对本机声音','还没收到本机声音状态。']:['check','刷新大屏声音状态','还没收到声音状态，请核对大屏。'];
    return null;
  }
  function action(s,st,board,cue,next,mode,voice){
    if(mode==='ended')return board?.minutes?['minutes','查看本场纪要','']:
      ['check','刷新本场纪要','正在等待纪要生成。'];
    const phaseNow=explicitPhase();
    if(phaseNow==='loading')return ['explicitLoading','正在加载节目单…','正在核对指定节目单和当前会议状态。'];
    if(phaseNow==='error'){
      const detail=explicitPlan()?.message||'请核对链接或稍后重试。';
      return ['explicitRetry','重新加载节目单','指定节目单未加载：'+detail];
    }
    if(phaseNow==='live-conflict')return ['takeoverCurrent','接管当前会议',
      '当前正在进行另一场会议，本页不会修改指定节目单。'];
    if(foreignLiveMeeting())return ['home','返回主页','另一场会议正在进行，请先结束它再开始本场。'];
    if(openGuard&&opened){
      scheduleOpeningSettle();
      return replacement?['switch','确认当前会议','先确认当前会议，不会重播或重复开场。']:
        ['wait','正在同步本场会议…','已确认开场，正在载入本场环节。'];
    }
    if(openGuard)return replacement?['switch','确认当前会议','场次已切换。先确认当前会议，不会自动开场。']:
      ['review','核对开会结果','上次开会请求未核实。只查询，不重复开始。'];
    if(mode==='live'){
      if(board?.action==='verify')return ['board','核对当前环节','正在核对当前环节，只核对不重播。'];
      if(board?.wait)return ['wait',mounted&&board.wait==='等待大屏确认…'?'等待本机画面确认…':board.wait,''];
      if(phase!=='discussing'){scheduleAutoVerify();return ['syncing','继续','正在确认会议状态…'];}
      if(board?.align)return ['align','回到当前：'+title(cue),mounted?'只回到当前环节，不播报、不切画面。':'只切回当前环节，不播报、不切大屏。'];
      // #923：TTS 失败（500/全静音）时不得把该句当作已播报并自动给出“下一步”。
      // 主操作改为重试本句；跳过/结束必须走横幅里的显式确认路径。
      const speech=speechIssue(s,board);
      if(speech){
        const script=speechRetryScript(board,cue);
        if(script)return ['speechRetry','重试本句',speechRetrying?'正在重试本句播报，等待语音恢复…':speech.detail];
        if(board?.action==='advance'&&next)return ['board','下一步：'+title(next),'语音合成失败，本句未播；本环节没有可重播台词，请核对后按确认继续。'];
        if(board?.action==='finish')return ['board','结束会议','语音合成失败，本句未播；本环节没有可重播台词，结束前会再确认一次。'];
        return ['check','核对当前环节','语音合成失败，本句未播，当前现场无声；请核对节目单或语音服务。'];
      }
      // Stopping is safe even if stage delivery or audio is unavailable. The
      // same-run board still verifies ownership, current position and consent.
      if(board?.action==='finish')return ['board','结束会议','结束前会再确认一次。'];
      if(heldAudience&&board?.action==='advance'&&s.program?.scene==='avatar_live'&&s.graphic?.program?.kind!=='deck'){
        const receiver=window.KunyuAudienceOpening.read(heldAudience,s);
        if(!receiver.ok&&st.writable&&st.connected&&!st.lastError&&!st.continuityPending){
          const raw=receiver.reason||'';
          const transient=/^正在/.test(raw);
          const issue=plainAudience(raw||'观众大屏播放尚未确认，不切换环节。');
          scheduleAudienceProof(transient?250:1200);
          if(transient)return ['syncing','下一步：'+title(next),issue];
          const reopen=receiver.fatal||/关闭|切换|刷新|旧版|旁观|覆盖|窗口|加载|播控|不可见/.test(raw);
          return ['audienceProof',reopen?'重新打开大屏':'继续',issue];
        }
      }
      const block=gap(s,st,'live');
      if(block)return block;
      if(board?.hostMuted)return ['check','刷新声音状态','主持已静音，请核对声音设置。'];
      if(voice.playing)return voice.degraded
        ?['wait','正在播报（仅语音）…','渲染服务不可用，当前仅语音播报；暂不切换环节。']
        :['wait','正在播报…','正在播报，暂不切换环节。'];
      if(board?.action==='advance'&&next)return ['board','下一步：'+title(next),board.notice||''];
      return ['check','核对当前环节','还没确认当前环节，暂不推进。'];
    }
    if(mode==='local'){
      if(s.meeting?.running)return ['check','核对当前会议','会议状态已变化，请刷新。'];
      if(!selected())return ['edit','准备本场节目单','先修改并保存本场节目单，再开始会议。'];
      if(!cue)return ['edit','添加会议环节','还没有可用环节。'];
      return ['edit','编辑节目单',''];
    }
    const localSync=compactPlanFor()?.status;
    if(localSync==='pending')return ['wait','正在同步节目单…','已保存到本机，正在确认同步。'];
    if(localSync==='conflict')return ['compare','核对新版本','别人已更新。本机稿不会覆盖新版。'];
    if(localSync==='error')return ['retry','重试同步','仅保存到本机，未同步前不能开会。'];
    if(!selected()||rundownProblem||window.KunyuRehearsalPlan?.unsynced())
      return ['edit','核对本场节目单','节目单还没有确认。'];
    if(window.KunyuRehearsal?.authRequired)return ['check','刷新授权状态','请从已授权入口进入。'];
    if(phase==='unknown'&&st.connected&&!st.lastError&&!st.continuityPending&&
       window.KunyuDirectorMeetingReturn?.initialSettled!==false){
      scheduleAutoVerify();
      return ['syncing','开始会议','正在确认现场…'];
    }
    // Formal opening belongs to the audience tab, not the director's player.
    if(separateOutput&&!mounted&&st.connected&&!st.lastError&&!st.continuityPending&&st.writable&&st.leaseId&&phase==='idle'&&
        !s.meeting?.running&&!endingMeeting&&!meetingWorkspaceKey&&!rehearsalSafe()&&s.audio?.muted===false&&
        s.program?.scene!=='blackout'&&window.KunyuDirectorMeetingReturn?.initialSettled!==false){
      if(needsPreparedFace())return ['blocked','开始会议','本场主持人画面尚未确认，请先连接或恢复直播大屏画面。'];
      return ['audienceStart','开始会议',s.stage?.mode==='lowband'?'大屏正在用低带宽预览，画面会比现场慢一点。':''];
    }
    if(separateOutput&&mounted&&st.writable&&!rehearsalSafe()&&phase==='idle'&&!s.meeting?.running)
      return ['closeLocalFirst','关闭本页播放','本页播放器仍打开。关闭后可从观众大屏开会。'];
    const block=gap(s,st,'ready');
    if(block)return block;
    const expected=proof(st,s);
    if(!expected)return ['check','核对开场准备','正在核对节目单和播出画面。'];
    if(!same(expected,availability)){
      if(openingProbe(expected))return ['wait','正在核对开场…','只核对节目单、画面和开会服务，不会开会。'];
      if(availabilityReason==='first_cue')return ['edit','编辑第一项',firstCueMessage()];
      if(availabilityReason==='voice_unverified')return ['availability','重查音色库','暂时查不到音色，请稍后重试。'];
      if(availabilityReason==='voice_service_unavailable')return ['availability','重试核对开场',TTS_UNAVAILABLE_COPY];
      if(availabilityReason==='voice_restricted')return ['blocked','开始会议','当前音色不能用于正式会议，请在「节目设置」中更换主持音色。'];
      if(availabilityReason==='host_changed')return ['blocked','开始会议','播出的主持人形象或音色与本场设置不一致，请核对「节目设置」。'];
      if(availabilityReason==='plan_changed')return ['edit','核对本场节目单','未确认本机稿已同步，暂不能开会。'];
      if(openingCheckIssue)return ['availability','重试核对开场',openingCheckIssue];
      if(availabilityReason==='stage_unready')
        return ['availability','重新核对画面',mounted?'本机画面已连接，但开场画面还没确认。保持本页播放，等播报结束再重试。':
          '已收到大屏状态，但开场画面还没确认。保持大屏播放，等播报结束再重试。'];
      if(availabilityReason==='busy')return ['availability','重新核对开场','开会服务还在处理请求。稍后可重试，不会重复开会。'];
      if(availabilityReason==='meeting_changed')return ['availability','核对当前会议','已有会议在进行或收尾。先确认当前会议，不会再次开会。'];
      if(availabilityReason==='lease_changed'||availabilityReason==='auth')
        return ['availability','核对编导权限','开会权限未确认。请检查当前接管状态或从已授权入口进入。'];
      if(availabilityReason==='unsupported')return ['availability','重新核对开场','此入口的开会服务不可用。确认服务已启用后再重试。'];
      if(availabilityReason==='transport'||availabilityReason==='deadline')
        return ['availability','重试核对开场','未收到开会服务回复。请检查连接后重试。'];
      return ['availability','重新核对开场','开会服务没有确认就绪。可以重试，不会开会。'];
    }
    if(needsOpeningSample()){
      if(sample&&sampleScreen===mounted)return ['stopOpeningSample','停止本机试听','样音只在本机播放。'];
      return ['openingSample',openingSampleFailed?'重试本机试听':'试听本机声音',openingSampleFailed?
        '样音未成功播放。请检查本机声音，也可跳过。':'样音只在本机播放。'];
    }
    return ['start','开始会议',''];
  }
  function audiencePicture(s,st,mode){
    const relevant=mode==='ready'||mode==='live';
    if(!relevant||!st.writable||!directorStageEntry(st,s).open){
      clearTimeout(stageOpenTimer);stageOpenTimer=stageOpenUntil=0;
    }
    if(!relevant)return null;
    const receiver=audienceIntent?.target||heldAudience;
    if(receiver&&st.connected&&!st.lastError&&!st.continuityPending&&!rehearsalSafe()&&
       s.audio?.muted===false&&s.stage?.output_local_muted===false&&s.program?.scene==='avatar_live'&&
       !s.graphic?.program&&window.KunyuAudienceOpening.read(receiver,s)?.receiver)return true;
    const scene=s.program?.scene;
    const ack=st.connected&&!st.lastError&&!st.continuityPending&&!rehearsalSafe()&&!directorSurfaceHint(s)&&validScreen(s);
    const drawn=s.graphic?.program?.kind==='deck'||(scene==='avatar_live'?directorFrameFresh(s):scene==='lower_third');
    const issue=deviceIssue(s);
    return !!(ack&&drawn&&(!issue||issue==='audio'||issue==='measuring'));
  }
  // Next-step dialog AI rewrite: reuse the draft-only copy-assist contract.
  const AI_STYLES={
    talk:{label:'更口语',brief:'改写为更口语、自然、可直接朗读的台词；保留原意、姓名、数字。不加说明。'},
    formal:{label:'更正式',brief:'改写为更正式、庄重、适合发布会正式场合的主持台词；保留原意、姓名、数字。不加说明。'},
    brief:{label:'更简洁',brief:'改写得更简洁、句子更短、适合现场朗读；保留原意、姓名、数字。不加说明。'},
    smooth:{label:'润色通顺',brief:'润色得更通顺、连贯、有节奏，适合现场朗读；不改变原意、姓名、数字和事实。不加说明。'},
    warm:{label:'更有感染力',brief:'改写为更有感染力、温暖自然、适合现场主持的台词；不过度煽情，保留原意、姓名、数字。不加说明。'},
    short:{label:'缩短 20%',brief:'在保留原意、姓名、数字的前提下缩短约 20%，适合现场朗读；不加说明。'},
    expand:{label:'扩写 20%',brief:'在保留原意、姓名、数字、不虚构事实的前提下扩写约 20%，补充自然过渡，适合现场朗读；不加说明。'},
    bridge:{label:'加过渡句',brief:'保留原句作为主体，在开头补一句自然的承上启下过渡，适合现场主持；不虚构事实、姓名、数字。不加说明。'}
  };
  for(const [key,spec] of Object.entries(AI_STYLES)){
    const b=document.createElement('button');
    b.type='button';b.dataset.nextAi=key;b.textContent=spec.label;b.title=spec.brief;
    b.setAttribute('aria-label',spec.label+'：'+spec.brief);
    b.onclick=()=>void aiRewriteNextPrep(key);
    $('guideNextAiStyles').append(b);
  }
  const prewarmInFlight=new Map();
  const prewarmControllers=new Map();
  let prewarmIdentityKey='';
  // The server key is authoritative (avatar/voice/engine/pipeline); this
  // client key keeps in-flight coalescing from bridging a presenter/voice or
  // meeting change while the HTTP request is still pending.
  function prewarmIdentity(){
    const s=KunyuRehearsal.state||{},pair=preparedHost();
    const avatar=String(pair?.avatar_id||s.display?.presenter||s.avatar?.id||'');
    const voice=String(pair?.voice||s.display?.voice||s.voice||'');
    return [avatar,voice,String(rundownId||''),String(s.meeting?.instance_id||'')].join('\u001f');
  }
  function abortPrewarm(kind){
    for(const [key,entry] of prewarmControllers){
      if(kind&&!key.startsWith(kind+'\n'))continue;
      clearTimeout(entry.timer);
      try{entry.ctrl.abort();}catch(_){}
      prewarmControllers.delete(key);
      prewarmInFlight.delete(key);
    }
  }
  function prewarmLine(kind,text){
    const value=String(text||'').trim();
    if(!value)return Promise.resolve(false);
    const identity=prewarmIdentity();
    if(prewarmIdentityKey&&prewarmIdentityKey!==identity)abortPrewarm();
    prewarmIdentityKey=identity;
    const key=kind+'\n'+identity+'\n'+value;
    if(prewarmInFlight.has(key))return prewarmInFlight.get(key);
    const ctrl=new AbortController();
    const timer=setTimeout(()=>{try{ctrl.abort();}catch(_){}},200000);
    prewarmControllers.set(key,{ctrl,timer});
    const job=(async()=>{
      try{
        const headers={'Content-Type':'application/json'};
        try{const token=localStorage.getItem('kunyu_control_token_v1');if(token)headers['X-Control-Token']=token;}catch(_){}
        const resp=await fetch(new URL('api/show/fixed-cache/line',location.href),{method:'POST',
          credentials:'same-origin',mode:'same-origin',redirect:'error',headers,
          signal:ctrl.signal,body:JSON.stringify({kind,text:value})});
        if(!resp.ok)return false;
        const data=await resp.json();
        const status=data?.data?.status;
        return status==='hit'||status==='built';
      }catch(_){return false;}
    })();
    prewarmInFlight.set(key,job);
    // Recheck the server cache after completion: voice and presenter can change.
    const cleanup=()=>{
      const entry=prewarmControllers.get(key);
      if(entry&&entry.ctrl===ctrl){clearTimeout(entry.timer);prewarmControllers.delete(key);}
      if(prewarmInFlight.get(key)===job)prewarmInFlight.delete(key);
    };
    void job.then(cleanup,cleanup);
    return job;
  }
  let scriptNoticeTimer=0,pendingNextEdit=null,nextAiController=null,nextConfirmBusy=false;
  function setNextAiDisabled(disabled){
    for(const b of $('guideNextAiStyles')?.querySelectorAll('button')||[]){
      b.disabled=disabled;
      if(disabled)b.removeAttribute('aria-busy');
    }
  }
  function nextEditIdentity(view){
    const run=window.KunyuDirectorMeetingReturn?.runBinding?.(),s=KunyuRehearsal.state||{},st=authority();
    return {meeting_key:String(run?.meeting_key||s.meeting?.meeting_key||''),
      instance_id:String(s.meeting?.instance_id||''),
      rundown_id:String(run?.rundown_id||view?.rundown||rundownId||''),
      lease_id:String(st.leaseId||''),
      from_id:String(view?.cue?.id||'')};
  }
  function sameNextEdit(pending,view){
    const s=KunyuRehearsal.state||{},st=authority();
    if(!pending||document.body.dataset.guide!=='live'||!onAir()||s.meeting?.running!==true||!st.writable)
      return false;
    const now=nextEditIdentity(view);
    if(!['instance_id','rundown_id','lease_id','from_id']
      .every(key=>!!pending[key]&&pending[key]===now[key]))return false;
    return !now.meeting_key||(!!pending.meeting_key&&pending.meeting_key===now.meeting_key);
  }
  function scriptNotice(message){
    clearTimeout(scriptNoticeTimer);scriptNoticeTimer=0;
    text('guideScriptNotice',message||'');
    if(message)scriptNoticeTimer=setTimeout(()=>{text('guideScriptNotice','');scriptNoticeTimer=0;},4000);
  }
  function openLocalStage(event){
    if(event&&(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey))return false;
    const link=$('rbStageOpen');
    if(!link)return false;
    if(typeof directorStageEntry==='function'&&
       !directorStageEntry(KunyuRehearsal.status(),KunyuRehearsal.state||{}).open){
      if(event)event.preventDefault();
      return false;
    }
    let target;
    try{
      const url=new URL(link.href,location.href);
      url.searchParams.set('show_control','1');
      // This tab's explicit/current rundown wins over the browser-wide last-opened hint.
      const plan=window.__kunyuStageTarget?.()||rundownId||window.KunyuRehearsalPlan?.lastRundown?.()||'';
      if(plan)url.searchParams.set('rundown_id',plan);
      else{url.searchParams.delete('rundown_id');url.searchParams.delete('rundown')}
      link.href=url.href;
      if(event)event.preventDefault();
      // Anchor navigation (target=kunyu-flow-stage rel=noopener) reloaded the
      // playing stage or spawned a second one. Focus an existing stage instead.
      target=window.KunyuAudienceOpening.take(url.href,plan||'');
    }catch(err){
      if(event)event.preventDefault();
      scriptNotice(err?.message||'大屏窗口未打开。请允许弹窗后再试。');
      return false;
    }
    stageWindow=target.win;
    // The operator just opened/focused the stage window; make that exact
    // window the proof target instead of keeping a closed/stale heldAudience
    // that would turn the next "下一步" into another repair-only click.
    if(rundownId&&target.plan===rundownId)heldAudience=target;
    try{target.win.focus?.();}catch(_){}
    clearTimeout(stageOpenTimer);
    stageOpenUntil=performance.now()+10000;
    stageOpenTimer=setTimeout(sync,10050);
    sync();
    return true;
  }
  $('guideStageLink').onclick=openAudienceFullscreen;
  document.addEventListener('click',event=>{
    if(!event.target?.closest?.('#rbStageOpen'))return;
    if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
    event.preventDefault();event.stopImmediatePropagation();
    openLocalStage(event);
  },true);
  if($('rbStageOpen'))$('rbStageOpen').onclick=openLocalStage;
  $('guideNextCancel').onclick=closeNextPrep;
  $('guideNextConfirm').onclick=()=>void confirmNextPrep();
  $('guideNextDialog').addEventListener('cancel',event=>{event.preventDefault();closeNextPrep();});
  // The left rundown mirrors the agenda rehearsal page: browsing a cue only
  // changes this desk's private preview, never the stage or the programme.
  const cueMemoryKey=()=>rundownId?'kunyu.guide.cue.v1.'+rundownId:'';
  function rememberedCue(){try{return rundownId?sessionStorage.getItem(cueMemoryKey())||'':''}catch(_){return ''}}
  function rememberCue(id){try{if(rundownId&&id)sessionStorage.setItem(cueMemoryKey(),id)}catch(_){}}
  function previewCue(id){
    const mode=document.body.dataset.guide;
    if(full||busy||onAir()||!['local','ready'].includes(mode)||document.querySelector('dialog[open]'))return;
    const list=playable(),index=list.findIndex(c=>c.id===id);
    if(index<0)return;
    if(mode==='ready'){
      if(cursor===index)return;
      cursor=index;rememberCue(id);pending='';recovery='';sync();
      return;
    }
    if(KunyuRehearsal.state?.meeting?.running||index===cursor)return;
    skippedArt=null;resetAudition();stopSample();step='preview';cursor=index;rememberCue(id);
    pending='';recovery='';resetOpeningProbe();$('guideDetails').open=false;sync();
  }
  let rundownKey='',rundownActive='',timelineKey='';
  function revealRundown(row){
    const list=$('guideRundown');
    if(!row||!list)return;
    const horizontal=window.matchMedia('(max-width:899px)').matches;
    if(horizontal){
      const left=row.offsetLeft,right=left+row.offsetWidth;
      if(left<list.scrollLeft)list.scrollLeft=Math.max(0,left-8);
      else if(right>list.scrollLeft+list.clientWidth)list.scrollLeft=right-list.clientWidth+8;
    }else{
      const top=row.offsetTop,bottom=top+row.offsetHeight;
      if(top<list.scrollTop)list.scrollTop=Math.max(0,top-8);
      else if(bottom>list.scrollTop+list.clientHeight)list.scrollTop=bottom-list.clientHeight+8;
    }
  }
  function syncTimeline(mode,list,activeIndex){
    const host=$('guideTimeline');if(!host)return;
    if(mode==='ended'||!list.length){show('guideTimeline',false);return;}
    show('guideTimeline',true);
    const key=JSON.stringify(list.map(c=>[c.id,title(c),Number(c.minutes)||0]));
    if(key!==timelineKey){
      timelineKey=key;
      host.replaceChildren(...list.map((c,index)=>{
        const seg=document.createElement('button');
        seg.type='button';seg.className='tl-seg';seg.dataset.guideTimelineCue=c.id;
        const minutes=Math.max(0,Number(c.minutes)||0);
        seg.style.flex=Math.max(1,minutes)+' 1 0';
        seg.title=String(index+1).padStart(2,'0')+' '+title(c)+' · '+minutes+' 分钟';
        seg.setAttribute('aria-label','跳到 '+title(c));
        return seg;
      }));
    }
    const segs=Array.from(host.querySelectorAll('.tl-seg'));
    segs.forEach((seg,index)=>{
      seg.classList.toggle('is-current',index===activeIndex);
      seg.classList.toggle('is-done',activeIndex>=0&&index<activeIndex);
      seg.disabled=mode==='live'&&index!==activeIndex;
      if(mode==='live'&&index!==activeIndex)seg.title='会议进行中，只能查看当前环节';else seg.title=String(index+1).padStart(2,'0')+' '+title(list[index])+' · '+(Number(list[index].minutes)||0)+' 分钟';
    });
  }
  function syncRundown(mode,list,activeIndex){
    const host=$('guideRundown');
    if(!host)return;
    const key=JSON.stringify(list.map(c=>[c.id,title(c),Number(c.minutes)||0]));
    if(key!==rundownKey){
      rundownKey=key;rundownActive='';
      const total=list.reduce((sum,c)=>sum+Math.max(0,Number(c.minutes)||0),0);
      const totalNode=$('guideRundownTotal');
      if(totalNode){
        const totalLabel=!total?'':total>=60?'共 '+(total%60?Math.floor(total/60)+' 小时 '+total%60+' 分':Math.floor(total/60)+' 小时'):'共 '+total+' 分钟';
        if(totalNode.textContent!==totalLabel)totalNode.textContent=totalLabel;
      }
      let elapsed=0;
      host.replaceChildren(...list.map((c,index)=>{
        const minutesValue=Math.max(0,Number(c.minutes)||0),start=Math.max(0,Math.floor(elapsed));
        elapsed+=minutesValue;
        const li=document.createElement('li'),row=document.createElement('button');
        row.type='button';row.className='dg-rundown-row';row.dataset.guideCue=c.id;
        row.dataset.guideStart=Math.floor(start/60)+':'+String(start%60).padStart(2,'0');
        const num=document.createElement('span');num.className='dg-cue-num';
        num.textContent=String(index+1).padStart(2,'0');
        const body=document.createElement('span');body.className='dg-cue-body';
        const name=document.createElement('span');name.className='dg-cue-name';name.textContent=title(c);
        const meta=document.createElement('span');meta.className='dg-cue-meta';
        const startLabel=document.createElement('span');startLabel.className='dg-cue-start';
        startLabel.textContent=row.dataset.guideStart+' 起';
        const minutes=document.createElement('span');minutes.className='dg-cue-min';
        minutes.textContent=minutesValue+' 分钟';
        const state=document.createElement('span');state.className='dg-cue-state';
        meta.append(startLabel,minutes,state);body.append(name,meta);row.append(num,body);li.append(row);
        return li;
      }));
    }
    const rows=Array.from(host.querySelectorAll('button[data-guide-cue]')),live=mode==='live';
    rows.forEach((row,index)=>{
      const current=index===activeIndex,cue=list[index];
      if(current)row.setAttribute('aria-current','step');else row.removeAttribute('aria-current');
      row.classList.toggle('is-done',activeIndex>=0&&index<activeIndex);
      row.classList.toggle('is-next',activeIndex>=0&&index===activeIndex+1);
      const state=row.querySelector('.dg-cue-state');
      if(state)state.textContent=index===activeIndex+1?'下一项':activeIndex>=0&&index<activeIndex?'已完成':'';
      row.disabled=live&&!current;
      if(live&&!current)row.title='会议进行中，只能由主按钮推进';else row.removeAttribute('title');
      row.setAttribute('aria-label',String(index+1).padStart(2,'0')+' '+title(cue)+'，'+(Number(cue.minutes)||0)+' 分钟，'+
        (row.dataset.guideStart||'0:00')+' 起'+(current?'，当前环节':''));
    });
    const active=rows[activeIndex],stamp=activeIndex+':'+(active?.dataset.guideCue||'');
    if(active&&stamp!==rundownActive){
      rundownActive=stamp;
      revealRundown(active);
    }
  }
  $('guideTimeline')?.addEventListener('click',event=>{
    const seg=event.target.closest?.('button[data-guide-timeline-cue]');
    if(!seg||seg.disabled)return;
    previewCue(seg.dataset.guideTimelineCue);
  });
  $('guideRundown').addEventListener('click',event=>{
    const row=event.target.closest?.('button[data-guide-cue]');
    if(!row||row.disabled)return;
    previewCue(row.dataset.guideCue);
  });
  function sync(current,phasePolled){
    if(current)phase=current;
    if(phasePolled===true)phaseObserved=true;
    const hostPhase=window.__kunyuHostPhase;
    if(hostPhase?.polled&&!phaseObserved){
      phaseObserved=true;
      if(phase==='unknown'&&hostPhase.value)phase=hostPhase.value;
    }
    if(initialBootPending()){
      if(document.body.dataset.guide!=='boot')document.body.dataset.guide='boot';
      return;
    }
    const stageOpenLink=$('rbStageOpen');
    if(stageOpenLink&&stageOpenLink.onclick!==openLocalStage)stageOpenLink.onclick=openLocalStage;
    if(heldAudience&&(heldAudience.plan!==rundownId||phase==='ended'||full))heldAudience=null;
    if(!heldAudience||full||phase==='ended'){clearTimeout(proofTimer);proofTimer=0;}
    if(cues!==plan){
      const saved=rememberedCue();
      const restored=playable().findIndex(c=>c.id===saved);
      plan=cues;cursor=restored>=0?restored:0;step=(openGuard&&openGuard.rundown_id===rundownId||selected())?'ready':'preview';samplePlan=false;pending='';resetOpeningProbe();stopSample();
    }
    const st=authority(),s=KunyuRehearsal.state||{};
    refreshLiveSession();
    const foreign=foreignLiveMeeting();
    const phaseNow=explicitPhase();
    const blockedControls=explicitBlocked()||foreign;
    const capBtn=$('guideCaptions');
    if(capBtn){
      const on=!!s.captions?.visible&&s.captions.mode!=='off';
      capBtn.disabled=!st.writable||rehearsalSafe()||blockedControls;
      capBtn.setAttribute('aria-pressed',String(on));
      capBtn.textContent=on?'字幕 开':'字幕 关';
      capBtn.title=blockedControls?'当前节目单或会议尚未核对':capBtn.disabled?'接管播控后可切换字幕':(on?'点击关闭字幕':'点击开启字幕');
    }
    const interruptBtn=$('guideInterrupt');
    if(interruptBtn){
      const interCtx=interruptContext();
      const stopReason=!st.writable?'接管播控后才能打断播报':
        blockedControls?'当前节目单或会议尚未核对':
        !interCtx.live?'会议开始后才能打断播报':
        interCtx.safe?'安全画面或静音中，恢复后才能打断播报':'';
      interruptBtn.disabled=!!stopReason;
      interruptBtn.title=stopReason||'打断当前播报或立即播报新台词';
    }
    if(interruptDialog?.open){
      if(st.writable&&!full&&!blockedControls&&onAir()&&interruptContextValid(interruptOpened))syncInterruptMode();
      else closeInterrupt();
    }
    const mode=phase==='ended'?'ended':foreign?'ready':onAir()?'live':step==='ready'?'ready':'local';
    const liveTools=mode==='live';
    show('guideCaptions',liveTools);
    show('guideInterrupt',liveTools);
    if(!liveTools&&interruptDialog?.open)closeInterrupt();
    if(stageDialog?.open&&(full||mode!=='ready'||!st.writable))closeStageDialog();
    if($('guideAgendaDialog')?.open&&(full||mode==='ended'))closeAgendaDialog();
    if($('guideNextDialog')?.open&&(full||mode!=='live'||!st.writable))closeNextPrep();
    if($('guideEditDialog')?.open&&(full||mode==='ended'||(cueEditTarget?.live&&!st.writable)))closeCueEdit();

    if(audition&&(full||mode!=='local'||audition.key!==rehearsalKey()||s.meeting?.running))resetAudition();
    const old=document.body.dataset.guide;
    if(full)delete document.body.dataset.guide;
    else if(old!==mode){
      document.body.dataset.guide=mode;
      if(mode==='local')document.dispatchEvent(new Event('kunyu:director-local-preview'));
    }
    if(sample&&(full||s.meeting?.running||(sampleScreen?mode!=='ready'||$('localStage')!==sampleScreen:mode!=='local')))stopSample();
    const modeLabel=phaseNow==='live-conflict'?'当前会议进行中':
      mode==='ended'?'会后':mode==='live'?'会议进行中':mode==='ready'?'开会准备':'演练中';
    const tools=full?fullNav:(mode==='ended'?$('guideEndActions'):$('guideModeTools'));
    if($('guideAdvanced').parentNode!==tools)tools.append($('guideAdvanced'));
    desk.classList.toggle('dg-full',full);
    // 返回按钮写的是它真正回到的那张卡的标题，不再新造页面名。
    // #742：竖栏只有 62px，标签压到 4 个字，单行；完整说法留给 aria-label 和鼠标提示。
    const railLabel=mode==='ended'?'返回会后':mode==='live'?'返回会议':mode==='ready'?'返回开会':'返回编导台';
    text('guideAdvancedText',full?railLabel:'打开完整编导台');
    const advanced=$('guideAdvanced');
    advanced.title=full?'回到「'+modeLabel+'」，这里不操作播控':'打开完整编导台';
    advanced.setAttribute('aria-label',full?'返回'+modeLabel:'打开完整编导台');
    devicePanel(s);
    if(full){
      show('guideRenderWarning',false);
      show('guideSpeechWarning',false);
      window.KunyuDirectorMirror?.deactivate?.();
      window.KunyuRehearsalWings?.show(false);return;
    }
    const renderIssue=renderDegraded(s);
    const showRenderWarning=!!renderIssue&&(mode==='ready'||mode==='live');
    const board=agendaBoard?.guideView?.(),list=playable(),i=Math.min(cursor,list.length-1);
    const speechIssueNow=mode==='live'?speechIssue(s,board):null;
    const showSpeechWarning=!!speechIssueNow;
    if(!showSpeechWarning)resetSpeechRetry();
    const cue=mode==='live'?board?.cue:list[i],next=mode==='live'?board?.next:list[i+1];
    const run=window.KunyuDirectorMeetingReturn?.runBinding?.();
    if(mode==='live'&&opened&&s.meeting?.running&&s.meeting.instance_id===opened.instance_id&&
       run?.meeting_key===opened.meeting_key&&run?.rundown_id===opened.rundown_id&&
       openGuard?.rundown_id===opened.rundown_id){protect(null);opened=null;recovery='';}
    text('guideMode',modeLabel);
    const renderCopy=renderDegradedCopy(renderIssue);
    show('guideRenderWarning',showRenderWarning);
    if(showRenderWarning){
      text('guideRenderTitle',renderCopy.title);
      text('guideRenderDetail',renderCopy.detail);
    }
    show('guideSpeechWarning',showSpeechWarning);
    if(showSpeechWarning){
      text('guideSpeechTitle',speechIssueNow.title);
      text('guideSpeechDetail',speechIssueNow.detail+(speechRetrying?' 正在重试本句播报…':''));
      const retryBtn=$('guideSpeechRetry'),diagBtn=$('guideSpeechDiag'),contBtn=$('guideSpeechContinue');
      if(retryBtn){retryBtn.disabled=busy||speechRetrying;retryBtn.textContent=speechRetrying?'正在重试…':'重试本句';}
      if(diagBtn)diagBtn.disabled=busy;
      if(contBtn){
        const canContinue=!speechRetrying&&!!board&&['advance','finish'].includes(board.action);
        show('guideSpeechContinue',canContinue);
        if(canContinue)contBtn.textContent=board.action==='finish'?'仍要结束会议':'仍要继续下一项';
      }
    }
    const modeNode=$('guideMode');
    if(modeNode)modeNode.title=mode==='local'?'演练模式：只在本机预览，不会切换观众画面':
      mode==='ready'?'开会准备：尚未开始正式会议':mode==='live'?'正式会议正在进行':'';
    text('guidePlan',phaseNow==='error'?'指定节目单未加载':phaseNow==='loading'?'正在加载指定节目单…':
      phaseNow==='live-conflict'?'当前会议':mode==='live'&&!st.writable?'只读':mode==='local'&&!selected()?'示例节目单':'');
    const picture=audiencePicture(s,st,mode);
    show('guideStage',picture!==null);
    const stageLabel=showRenderWarning
      ?(showSpeechWarning?'人物画面：不可用 · 语音异常':'人物画面：不可用（仅语音兜底）')
      :!mounted&&directorBackgroundStage(s)?'大屏已连接'
      :(mounted?'本机画面：':'观众画面：')+(picture?'已确认':'未确认')+(showSpeechWarning?' · 语音异常':'');
    text('guideStage',picture===null?'':stageLabel);
    const stageNode=$('guideStage');
    if(stageNode){if(showRenderWarning||showSpeechWarning)stageNode.dataset.tone='warn';else delete stageNode.dataset.tone;}
    show('guidePosition',mode!=='ended');
    const at=cue?list.findIndex(c=>c.id===cue.id):-1;
    syncRundown(mode,list,at);
    syncTimeline(mode,list,at);
    const order=at<0?'':' · 第 '+String(at+1).padStart(2,'0')+'／'+String(list.length).padStart(2,'0')+' 项';
    const positionText=(mode==='ready'?(i>0?'当前预览':'开场环节'):mode==='local'?'当前预览':'当前环节')+order;
    text('guidePosition',positionText);
    $('guidePosition')?.setAttribute('aria-label',(positionText||'会议议程')+'，打开会议议程');
    $('guidePosition')?.setAttribute('title','查看会议议程');
    text('guideTitle',phaseNow==='error'?'指定节目单未加载':phaseNow==='loading'?'正在加载指定节目单…':
      mode==='ended'?'会议已结束':cue?title(cue):mode==='live'?'正在核对当前环节':'还没有会议环节');
    text('dgCrumb',phaseNow==='error'?'指定节目单未加载':phaseNow==='loading'?'正在加载…':
      cue&&mode!=='ended'?title(cue):mode==='ended'?'会议已结束':'会议进行台');
    const owner=c=>c?.owner&&list.filter(row=>title(row)===title(c)).length>1?' · '+c.owner:'';
    show('guideOwner',mode!=='ended'&&!!owner(cue));
    text('guideOwner',cue?.owner||'');
    timingState={mode,cue,timing:board?.timing||null,
      totalPlannedSec:list.reduce((sum,row)=>sum+(Number(row.minutes)||0),0)*60};
    paintTiming();
    show('guideFollowing',!!cue&&mode!=='ended');
    text('guideFollowingName',next?title(next)+owner(next):mode==='live'&&board?.action!=='finish'?'等待确认':'已是最后一项');
    const npBox=$('dgNextPreview'),npTitle=$('dgNextPreviewTitle'),npDur=$('dgNextPreviewDur'),npLine=$('dgNextPreviewLine'),npState=$('dgNextPreviewState'),npBtn=$('dgNextPreviewBtn');
    if(npBox){
      const showNp=mode!=='ended'&&!!next&&phaseNow!=='error'&&phaseNow!=='loading';
      show('dgNextPreview',showNp);
      if(showNp){
        const ni=list.indexOf(next);
        text('dgNextPreviewTitle',(ni>=0?String(ni+1).padStart(2,'0')+' · ':'')+title(next));
        const mins=Number(next.minutes)||0;
        text('dgNextPreviewDur',mins?mins+' 分钟':'');
        const rawLine=String(next.content||'').trim().replace(/\s+/g,' ');
        const snippet=rawLine?rawLine.slice(0,88)+(Array.from(rawLine).length>88?'…':''):'（本项未配置台词）';
        text('dgNextPreviewLine',snippet);
        const canAdvance=mode==='live'&&!!st?.writable&&!blockedControls&&board?.action==='advance'&&!busy;
        if(npBtn)show('dgNextPreviewBtn',canAdvance);
        if(npBtn)npBtn.disabled=!canAdvance;
        text('dgNextPreviewState',canAdvance?'确认后切屏并播报':mode==='live'?(st?.writable?'核对后可推进':'只读预览'):'预演下一项');
      }
    }
    const stageOnlineNow=!!(s?.stage?.online&&!s?.stage?.stale);
    const stageLiveNow=mode==='live'&&stageOnlineNow&&s?.stage?.connected!==false;
    desk.dataset.stageOnline=stageOnlineNow?'1':'0';
    desk.dataset.stageLive=stageLiveNow?'1':'0';
    const clipped=id=>{const el=$(id);return el.scrollHeight>el.clientHeight+1;};
    const fullTitles=[cue&&clipped('guideTitle')?'当前：'+title(cue):'',
      next&&clipped('guideFollowingName')?'下一项：'+title(next)+owner(next):''].filter(Boolean);
    show('guideFullTitle',mode!=='ended'&&!!fullTitles.length);
    text('guideFullTitle',fullTitles.join('\n'));
    paintEndSummary(mode,s,board,list);
    show('guideDetails',mode!=='ended');
    previewSurface(mode,cue,s,!mounted&&picture,showRenderWarning?renderIssue:null,speechIssueNow);
    if(surfaceExpanded&&(full||mode==='ended'||$('guideSurface').hidden))setSurfaceExpanded(false);
    const canPreview=false;
    const reviewed=['done','skipped'].includes(audition?.state);
    show('guideAudioOnly',artGap==='retry'&&!listening()&&!s.meeting?.running&&!openGuard);
    text('guideAudioOnly',cue?.content?.trim()&&!reviewed?'仅听台词':'跳过画面');
    show('guideSkip',!artGap&&canPreview&&!reviewed&&!listening());
    show('guideReplay',!artGap&&canPreview&&reviewed);
    text('guideReplay',audition?.state==='skipped'?'试听':'重听');
    text('guideScriptTitle',!cue||mode==='ended'?'':'计划台词');
    const liveSpeech=mode==='live'?liveVoice(s,st,board):null;
    text('guideVoiceState',liveSpeech?.label||'');
    syncCaption(s,liveSpeech,mode==='live'?captionIdentity(s,st,board):null);
    text('guideDetailTitle','更多操作');
    show('guideScript',mode!=='ended');
    show('guideEdit',mode==='local'||mode==='ready');
    const cueEditable=mode==='live'&&!!board?.aligned&&st.writable&&!blockedControls;
    const planEditable=(mode==='local'||mode==='ready')&&(mode!=='ready'||selected());
    show('guideCueEdit',cueEditable||planEditable);
    text('guideCueEdit','改台词');
    $('guideCueEdit')?.setAttribute('aria-label',cueEditable?'修改本环节台词':'修改节目单');
    const showEndLive=mode==='live'&&st.writable&&!blockedControls&&board?.action!=='finish';
    show('guideEndLive',showEndLive);
    const endLiveBtn=$('guideEndLive');
    if(endLiveBtn)endLiveBtn.disabled=busy||endingMeeting;
    dgSyncGraphicBar(s,st,mode);
    const opsDot=$('dgSbOpsDot');
    if(opsDot){
      const hasAlert=!!((!$('dgNavDiagBadge')?.hidden&&$('dgNavDiagBadge')?.textContent?.trim())||(!$('dgNavPfBadge')?.hidden&&$('dgNavPfBadge')?.textContent?.trim()));
      opsDot.hidden=!hasAlert;
    }
    const localStatus=mode==='local'?compactPlanFor()?.status:'';
    show('guideRetrySync',localStatus==='error');show('guideReviewSync',localStatus==='conflict');
    show('guideBack',false);
    const offerExample=false;
    const edit=$('guideEdit'),parent=desk.querySelector('.dg-detail-actions');
    if(edit.parentNode!==parent)parent.append(edit);
    text('guideEdit','编辑节目单');
    show('guideRehearse',false);
    text('guideRehearse','返回编辑');
    show('guideFinish',false);
    const explicitTitle=phaseNow==='error'||phaseNow==='loading';
    const hasScript=!explicitTitle&&!!cue?.content?.trim();
    const script=explicitTitle?'':hasScript?cue.content.trim():(cue?'本项没有主持台词。':'');
    if($('guideScript').textContent!==script)$('guideScript').scrollTop=0;
    text('guideScript',script);
    $('guideScript').classList.toggle('is-empty',!!cue&&!hasScript);
    requestAnimationFrame(paintScriptFade);
    const deckLine=cue?.deck?'PPT：'+cue.deck.title+' · 第 '+deckPageOf(cue)+' 页':'';
    show('guideMaterial',mode!=='ended'&&!!deckLine);
    text('guideMaterial',deckLine);
    const chosen=preparedHost()?.voice||'zh_meet_f01';
    if(voice!==chosen){if(!sampleScreen)stopSample();voice=chosen;}
    const sampleAllowed=false;
    show('guideAudio',sampleAllowed);show('guideAudioState',sampleAllowed);
    const [nextAction,baseLabel,hint]=action(s,st,board,cue,next,mode,liveSpeech);
    let label=baseLabel;
    let actionHint=hint;
    if(showRenderWarning&&mode==='ready'&&['audienceStart','start'].includes(nextAction)){
      label='仅语音继续';
      actionHint='渲染服务不可用：人物画面不可用，继续将仅有语音播报；请检查渲染服务后重试。';
    }
    if(showSpeechWarning&&nextAction==='speechRetry'&&speechRetrying){
      label='正在重试…';
      actionHint='正在重试本句播报，等待语音恢复…';
    }
    if(sampleScreen&&nextAction!=='stopOpeningSample')stopSample();
    if(active!==nextAction){pending='';syncingSince=performance.now();}
    active=nextAction;
    show('guideRemote',active==='device'&&!busy&&!$('rbStageOpen')?.hidden);
    const stageLink=$('guideStageLink');
    if(stageLink){
      const stageLinkOn=!full&&mode==='ready'&&separateOutput&&!!rundownId&&!foreignLiveMeeting();
      show('guideStageLink',stageLinkOn);
      if(stageLinkOn){stageLink.title='打开直播大屏';stageLink.setAttribute('aria-label','打开直播大屏');}
    }
    const localHint={pending:'已保存到本机，正在同步。不影响大屏。',error:'仅保存到本机，开会前需重试同步。',
      conflict:'别人已更新节目单。本机稿未覆盖新版。',synced:'节目单已同步，不会影响大屏。'}[localStatus];
    const checking=openingCheck?openingCheckCopy(openingCheck):null;
    // Keep the read-only result visible even when the missing screen dictates
    // a different next action. This is not a receipt for the original audio.
    const reviewedLive=mode==='live'&&cue&&board?.reviewedCue===cue.id&&active!=='board'&&!showSpeechWarning;
    const checkedTitle=reviewedLive?Array.from(title(cue)):[];
    const screenHint=reviewedLive?'已核对「'+(checkedTitle.length>20?checkedTitle.slice(0,20).join('')+'…':title(cue))+'」，主持进度已同步。'+(active==='board'&&next?'可以继续下一步。':actionHint):actionHint;
    const statusText=displayCopy(busy?checking?.[1]||pending||'正在确认，请稍候…':recovery||pending||localHint||screenHint);
    text('guideStatus',statusText);
    const warning=!busy&&!!statusText&&(active==='edit'||active==='blocked'||active==='retry'||active==='compare'||
      /(还没有确认|未确认|未同步|尚未同步|尚未确认|暂不能|仅保存到本机|只保存到本机|未覆盖|请先|渲染服务不可用|仅语音|语音合成（TTS）服务不可用|语音合成失败|语音只输出|语音失败|当前无声)/.test(statusText));
    if(warning)$('guideStatus').dataset.tone='warn';else delete $('guideStatus').dataset.tone;
    const leaseOwnerRaw=String(s?.lease?.owner||st?.owner||'').trim();
    const leaseShort=leaseOwnerRaw?dgShortActor(leaseOwnerRaw):'';
    const isReadonlyOther=statusText.trim()==='另一位编导正在控制';
    desk.dataset.redundantLeaseNote=(isReadonlyOther&&!warning&&!busy&&!localHint&&!pending&&!recovery)?'1':'0';
    if(isReadonlyOther&&leaseShort&&$('guidePlan')&&!$('guidePlan').textContent.includes(leaseShort)){
      text('guidePlan','只读 · '+leaseShort);
    }
    const nextHint=showSpeechWarning
      ?(speechRetrying?'正在重试本句播报…':'当前现场无声：先重试本句，或检查语音合成服务（8002/8004）后重试。')
      :active==='board'&&board?.action==='advance'?'下一步会先打开确认，确认后才切换观众画面':
      active==='board'&&board?.action==='finish'?'结束前会再确认一次':
      active==='start'||active==='audienceStart'?(showRenderWarning?'渲染服务不可用：仅语音继续，或检查渲染服务后重试。':'开始前会再确认一次'):'';
    show('guideNextHint',!!nextHint&&!busy);
    text('guideNextHint',nextHint);
    show('guideMore',mode!=='ended');
    syncAgendaDialog(mode,list,at);
    show('guideNext',active!=='minutes');
    show('guideOpeningSkip',active==='openingSample'&&!busy);
    show('guideHome',mode==='ended');
    if(foreign||phaseNow==='live-conflict')show('guideHome',true);
    show('guideMinutes',active==='minutes');
    if(active==='minutes')$('guideMinutes').href=board.minutes;else $('guideMinutes').removeAttribute('href');
    const long=Array.from(label).length>24;
    const short=active==='align'?'回到当前环节':active==='preview'?'预览下一项':active==='board'&&next?'下一步：第 '+(list.indexOf(next)+1)+' 项':
      active==='start'?'开始会议':label;
    const speechRetryPending=active==='speechRetry'&&speechRetrying;
    const nextLabel=busy?checking?.[0]||'请稍候…':speechRetryPending?'正在重试…':long?short:label;
    const nextLabelNode=$('guideNext').querySelector('.dg-next-label');
    if(nextLabelNode){if(nextLabelNode.textContent!==nextLabel)nextLabelNode.textContent=nextLabel;}
    else text('guideNext',nextLabel);
    $('guideNext').setAttribute('aria-label',nextLabel);
    $('guideNext').title=nextLabel;
    const forwarded=active==='device'?$('localStageButton'):active.startsWith('rb')&&$(active);
    const settling=(active==='preview'||active==='ready'||active==='listen')&&performance.now()<localUntil;
    $('guideNext').disabled=busy||settling||speechRetryPending||active==='wait'||active==='blocked'||active==='acquiring'||
      active==='explicitLoading'||
      active==='syncing'&&(syncBusy||syncTimer!==0||performance.now()-syncingSince<2000)||
      active==='availability'&&loading||!!(forwarded&&(forwarded.disabled||forwarded.hidden));
    for(const id of ['guideEdit','guideCueEdit','guideBack','guideRehearse','guideFinish','guideAdvanced'])
      $(id).disabled=busy||blockedControls;
    dgRenderProps();
    if(dgView==='diag')dgRenderLocalStatus();
    if(openingFocus){
      if(!focusAvailable()||performance.now()>openingFocus.until)openingFocus=null;
      else if(!busy&&!openGuard&&phase==='discussing'&&s.meeting?.running&&
          s.meeting.instance_id===openingFocus.instance_id&&run?.meeting_key===openingFocus.meeting_key&&
          run?.rundown_id===openingFocus.rundown_id&&cue){
        const first=openingFocus.cueId;openingFocus=null;
        if(cue.id===first)focus();
      }
    }
    scheduleAutoAcquire();
  }
  function focus(){
    $('guideTitle').focus({preventScroll:true});window.scrollTo({top:0});
  }
  function local(value,index=0){
    if(onAir()||busy)return;
    skippedArt=null;resetAudition();stopSample();step=value;cursor=index;if(value==='preview')rememberCue(playable()[index]?.id);pending='';recovery='';resetOpeningProbe();$('guideDetails').open=false;sync();focus();
  }
  function fullMode(value){
    if(busy)return;
    dgRestoreDocs();
    dgSetView('stage');
    if(value)setSurfaceExpanded(false);
    stopSample();full=value;if(full){openingFocus=null;resetOpeningProbe();}
    if(!value){
      if(mounted&&!onAir())step='ready';
      if(!$('diagView').hidden)closeDiag();
      if(tab!=='agenda'||side!=='edit')document.querySelector('[data-tab="agenda"]').click();
    }
    sync();agendaBoard?.render();$('guideAdvanced').focus({preventScroll:true});window.scrollTo({top:0});
  }
  function closeCueEdit(){
    cueEditToken++;cueEditBusy=false;cueEditTarget=null;
    const d=$('guideEditDialog');
    if(d?.open)d.close();
  }
  function openCueEdit(){
    const mode=document.body.dataset.guide;
    let cue=null,live=false;
    if(mode==='local'||mode==='ready'){cue=currentCue();}
    else if(mode==='live'){
      const board=agendaBoard?.guideView?.();
      if(!onAir()||busy||!authority().writable||!board?.aligned||!board.cue)return;
      cue=board.cue;live=true;
    }else return;
    if(!cue?.id)return;
    const d=$('guideEditDialog');
    if(!d)return;
    cueEditDialog=d;
    cueEditToken++;
    cueEditBusy=false;
    cueEditTarget={cue,live,mode,token:cueEditToken};
    $('guideEditTitle').textContent=(live?'改当前环节台词：':'改本环节台词：')+(cue.title||'');
    $('guideEditInput').value=String(cue.content||'');
    $('guideEditStatus').textContent='';
    const ok=$('guideEditConfirm');ok.disabled=false;ok.textContent='保存台词';
    if(!d.open)d.showModal();
    try{$('guideEditInput').focus({preventScroll:true});}catch(_){}
  }
  async function confirmCueEdit(){
    const target=cueEditTarget,d=$('guideEditDialog'),ok=$('guideEditConfirm'),status=$('guideEditStatus');
    if(!target||!d?.open||cueEditBusy||ok?.disabled)return;
    const token=target.token,text=String($('guideEditInput')?.value??'');
    if(text===String(target.cue.content||'')){closeCueEdit();return;}
    const stale=()=>token!==cueEditToken||cueEditTarget!==target||!d.open;
    const modeStale=()=>document.body.dataset.guide!==target.mode;
    const sameCue=()=>target.live?(agendaBoard?.guideView?.().cue?.id===target.cue.id):(currentCue()?.id===target.cue.id);
    cueEditBusy=true;if(ok){ok.disabled=true;ok.textContent='保存中…';}if(status)status.textContent='';
    try{
      if(modeStale()||!sameCue()){if(!stale()){closeCueEdit();recovery='会议或环节已变化，未保存。';sync();}return;}
      if(target.live){
        if(typeof saveGuideCueScriptLive!=='function')throw Error('无法保存台词。');
        const result=await saveGuideCueScriptLive(target.cue.id,text,()=>!stale()&&!modeStale()&&sameCue()&&!!authority().writable);
        if(stale())return;
        if(!result?.ok){if(status)status.textContent=result?.message||'台词未能保存，请重试。';return;}
      }else{
        if(typeof saveGuideCueScript!=='function')throw Error('无法保存台词。');
        const result=saveGuideCueScript(target.cue.id,text);
        if(stale())return;
        if(!result?.ok){if(status)status.textContent=result?.message||'台词未能保存，请重试。';return;}
      }
      closeCueEdit();
      try{note('本环节台词已保存到本场节目单','stage');}catch(_){}
      sync();
    }catch(err){
      if(!stale()&&status)status.textContent='台词未能保存：'+(err?.message||err);
    }finally{
      cueEditBusy=false;
      if(d.open&&ok){ok.disabled=false;ok.textContent='保存台词';}
    }
  }
  $('guideAdvanced').onclick=()=>fullMode(!full);
  $('guideRehearse').onclick=()=>{
    if(busy||onAir())return;
    if(mounted)$('localStageButton').click();
    local('preview');
  };
  $('guideBack').onclick=()=>local('preview',Math.max(0,cursor-1));
  $('guideEdit').onclick=()=>{if(!onAir()&&!busy&&!meetingWorkspaceKey){resetAudition();stopSample();sync();openDesk();}};
  $('guideCueEdit').onclick=openCueEdit;
  $('guideEditCancel')?.addEventListener('click',closeCueEdit);
  $('guideEditConfirm')?.addEventListener('click',()=>void confirmCueEdit());
  $('guideEditDialog')?.addEventListener('cancel',event=>{event.preventDefault();closeCueEdit();});
  $('guideFinish').onclick=()=>local('ready');
  $('guideRetrySync').onclick=()=>{void syncCompact();};
  $('guideReviewSync').onclick=reviewCompact;
  $('guideMinutes').onclick=event=>{
    const href=agendaBoard?.guideView?.().minutes;
    if(full||phase!=='ended'||!href||new URL(href,location.href).href!==$('guideMinutes').href)event.preventDefault();
  };
  $('guideEndLive').onclick=async()=>{
    if(full||busy||endingMeeting)return;
    const btn=$('guideEndLive');
    if(typeof window.endMeetingAndStage!=='function')return;
    try{
      await window.endMeetingAndStage(btn);
      await readOnly();
    }finally{
      sync();
    }
  };
  $('dgDockGraphic')?.addEventListener('click',()=>dgOpenDocsDrawer());
  $('dgNextPreviewBtn')?.addEventListener('click',()=>{const b=$('guideNext');if(b&&!b.hidden&&!b.disabled)b.click();});
  let dgGraphicBusy=false;
  function dgGraphicTitle(item){
    const raw=String(item?.kind==='deck'?(item.title||item.text||'演示文稿'):(item?.title||item?.text||'屏幕资料')).trim();
    const chars=Array.from(raw.replace(/\s+/g,' '));
    return chars.length>24?chars.slice(0,24).join('')+'…':chars.join('');
  }
  function dgSyncGraphicBar(s,st,mode){
    const bar=$('dgGraphicBar');
    if(!bar)return;
    const g=s?.graphic||{},prog=g.program,prev=g.preview;
    const progIsGraphic=!!(prog&&(prog.kind==='material'||prog.kind==='deck'));
    const prevIsGraphic=!!(!progIsGraphic&&prev&&(prev.kind==='material'||prev.kind==='deck'));
    const hasGraphic=mode!=='ended'&&(progIsGraphic||prevIsGraphic);
    show('dgGraphicBar',hasGraphic);
    show('dgDockGraphic',mode!=='ended'&&!hasGraphic);
    if(dgDrawerOpen){dgSyncDrawerNow();dgRenderDrawerList();}
    if(!hasGraphic)return;
    const foreign=progIsGraphic&&!!(rundownId&&prog.rundown_id&&prog.rundown_id!==rundownId);
    const pages=progIsGraphic?(Number(prog.pages)||1):1;
    const planned=progIsGraphic?(KunyuRehearsal?.plannedProgramPage?.()||Number(prog.page)||1):1;
    const canWrite=!!(st?.writable&&!dgGraphicBusy&&!rundownProblem&&!rehearsalSafe());
    show('dgGraphicDot',progIsGraphic);
    if(progIsGraphic){
      if(prog.kind==='deck'&&prog.id)dgSaveDeckPage(prog.id,planned);
      text('dgGraphicLabel',(prog.kind==='deck'?'文稿 · ':'资料 · ')+dgGraphicTitle(prog));
      show('dgGraphicPage',pages>1);
      if(pages>1)text('dgGraphicPage','第 '+planned+' / '+pages+' 页');
      show('dgGraphicPrev',pages>1);
      show('dgGraphicNext',pages>1);
      show('dgGraphicClear',!foreign);
      const prevBtn=$('dgGraphicPrev'),nextBtn=$('dgGraphicNext'),clearBtn=$('dgGraphicClear');
      if(prevBtn)prevBtn.disabled=!canWrite||foreign||planned<=1;
      if(nextBtn)nextBtn.disabled=!canWrite||foreign||planned>=pages;
      if(clearBtn)clearBtn.disabled=!canWrite||foreign;
      text('dgGraphicOpen','切换资料');
    }else{
      text('dgGraphicLabel','待播'+(prev.kind==='deck'?'文稿 · ':'资料 · ')+dgGraphicTitle(prev));
      show('dgGraphicPage',false);
      show('dgGraphicPrev',false);
      show('dgGraphicNext',false);
      show('dgGraphicClear',false);
      text('dgGraphicOpen','去上屏…');
    }
  }
  async function dgTurnGraphic(step){
    const s=KunyuRehearsal.state||{},st=authority(),prog=s.graphic?.program;
    if(dgGraphicBusy||!st.writable||rundownProblem||rehearsalSafe()||!prog||!['material','deck'].includes(prog.kind))return;
    dgGraphicBusy=true;sync();
    try{
      await KunyuRehearsal.turnProgramPage(step);
      await KunyuRehearsal.freshState?.().catch(()=>{});
    }catch(err){
      recovery='翻页未生效：'+(err?.message||'请重试');
    }finally{dgGraphicBusy=false;sync();}
  }
  async function dgClearGraphic(){
    const s=KunyuRehearsal.state||{},st=authority(),prog=s.graphic?.program;
    if(dgGraphicBusy||!st.writable||rundownProblem||rehearsalSafe()||!prog||!['material','deck'].includes(prog.kind))return;
    if(rundownId&&prog.rundown_id&&prog.rundown_id!==rundownId)return;
    const expectedId=prog.id,expectedKind=prog.kind;
    dgGraphicBusy=true;sync();
    try{
      await checkedOutput('graphic_clear',{target:'program'},s,st.leaseId,()=>{
        const cur=KunyuRehearsal.state?.graphic?.program;
        return !!cur&&cur.id===expectedId&&cur.kind===expectedKind&&!rehearsalSafe()&&!rundownProblem;
      });
      await KunyuRehearsal.freshState?.().catch(()=>{});
    }catch(err){
      recovery='撤下资料未生效：'+(err?.message||'请重试');
    }finally{dgGraphicBusy=false;sync();}
  }
  $('dgGraphicDrawer')?.addEventListener('click',()=>dgOpenDocsDrawer());
  $('dgGraphicOpen')?.addEventListener('click',()=>dgSetView('docs'));
  $('dgGraphicPrev')?.addEventListener('click',()=>void dgTurnGraphic(-1));
  $('dgGraphicNext')?.addEventListener('click',()=>void dgTurnGraphic(1));
  $('dgGraphicClear')?.addEventListener('click',()=>void dgClearGraphic());

  let dgDrawerOpen=false,dgDrawerDecks=[],dgDrawerLoading=false,dgDrawerError='',dgDrawerQuery='',dgDrawerBusy=false,dgDrawerTab='decks';
  const DG_DECK_PAGE_KEY='kunyu_deck_last_page_v1';
  const dgDateFmt=(()=>{try{return new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});}catch(_){return null;}})();
  function dgFmtDeckTime(raw){if(!raw)return '';const d=new Date(raw);if(isNaN(d.getTime()))return '';if(dgDateFmt){try{return dgDateFmt.format(d).replace(/\//g,'-');}catch(_){}}return String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');}
  function dgReadDeckPages(){try{return JSON.parse(sessionStorage.getItem(DG_DECK_PAGE_KEY)||'{}')||{};}catch(_){return {};}}
  function dgSaveDeckPage(id,page){if(!id)return;const n=Math.max(1,Number(page)||1);try{const m=dgReadDeckPages();if(m[id]===n)return;m[id]=n;sessionStorage.setItem(DG_DECK_PAGE_KEY,JSON.stringify(m));}catch(_){}}
  function dgLastPageOf(id,total){const n=Number(dgReadDeckPages()[id])||1;return Math.max(1,Math.min(Math.max(1,Number(total)||1),n));}
  function dgSetDrawerTab(tabName){dgDrawerTab=tabName==='text'?'text':'decks';desk.querySelectorAll('[data-dg-drawer-tab]').forEach(b=>{const on=b.dataset.dgDrawerTab===dgDrawerTab;b.classList.toggle('is-active',on);b.setAttribute('aria-selected',String(on));});show('dgDrawerDecksPane',dgDrawerTab==='decks');show('dgDrawerTextPane',dgDrawerTab==='text');if(dgDrawerTab==='text')dgSyncDrawerTextBtn();try{if(dgDrawerTab==='text')$('dgDrawerTextInput')?.focus({preventScroll:true});else $('dgDrawerSearch')?.focus({preventScroll:true});}catch(_){}}
  function dgSyncDrawerTextBtn(){const inp=$('dgDrawerTextInput'),cnt=$('dgDrawerTextCount'),btn=$('dgDrawerTextPush');const val=String(inp?.value||'');const len=Array.from(val).length;if(cnt)cnt.textContent=len+' / 6000';const st=authority();if(btn){btn.disabled=!val.trim()||!st?.writable||dgDrawerBusy||dgGraphicBusy||!!rundownProblem||rehearsalSafe();btn.title=!st?.writable?'请先点上方「接管播控」':'';}}
  function dgSyncDrawerNow(){
    if(!dgDrawerOpen)return;
    const s=KunyuRehearsal.state||{},st=authority(),prog=s.graphic?.program;
    const live=!!(prog&&(prog.kind==='material'||prog.kind==='deck'));
    const dot=$('dgDrawerLiveDot');if(dot)dot.hidden=!live;
    const foreign=live&&!!(rundownId&&prog.rundown_id&&prog.rundown_id!==rundownId);
    const pages=live?(Number(prog.pages)||1):1;
    const planned=live?(KunyuRehearsal?.plannedProgramPage?.()||Number(prog.page)||1):1;
    const canWrite=!!(st?.writable&&!dgGraphicBusy&&!dgDrawerBusy&&!rundownProblem&&!rehearsalSafe());
    if(live&&prog.kind==='deck'&&prog.id)dgSaveDeckPage(prog.id,planned);
    text('dgDrawerNowLabel',live?((prog.kind==='deck'?'播出中 · ':'资料中 · ')+dgGraphicTitle(prog)):(st?.writable?'当前无资料上屏':'当前只读'));
    show('dgDrawerNowPage',live&&pages>1);
    if(live&&pages>1)text('dgDrawerNowPage','第 '+planned+' / '+pages+' 页');
    show('dgDrawerKeyHint',live&&pages>1&&canWrite&&!foreign);
    show('dgDrawerTakeControl',!st?.writable&&!dgDrawerBusy);
    show('dgDrawerPrev',live&&pages>1);
    show('dgDrawerNext',live&&pages>1);
    show('dgDrawerClear',live&&!foreign);
    if($('dgDrawerPrev'))$('dgDrawerPrev').disabled=!canWrite||foreign||planned<=1;
    if($('dgDrawerNext'))$('dgDrawerNext').disabled=!canWrite||foreign||planned>=pages;
    if($('dgDrawerClear'))$('dgDrawerClear').disabled=!canWrite||foreign;
    dgSyncDrawerTextBtn();
  }
  function dgRenderDrawerList(){
    const host=$('dgDrawerList');if(!host)return;
    host.replaceChildren();
    if(dgDrawerLoading){host.append(dgEl('div','dg-drawer-empty','正在读取文稿列表…'));return;}
    if(dgDrawerError){host.append(dgEl('div','dg-drawer-empty','读取失败：'+dgDrawerError));return;}
    const q=dgDrawerQuery.trim().toLowerCase();
    const list=q?dgDrawerDecks.filter(d=>String(d.title||'').toLowerCase().includes(q)):dgDrawerDecks;
    if(!list.length){
      host.append(dgEl('div','dg-drawer-empty',q?'没有匹配的文稿。':'还没有上传文稿，点击下方「管理全部资料…」添加。'));
      return;
    }
    const s=KunyuRehearsal.state||{},st=authority(),prog=s.graphic?.program;
    const foreign=!!(prog&&(prog.kind==='material'||prog.kind==='deck')&&rundownId&&prog.rundown_id&&prog.rundown_id!==rundownId);
    const canTake=!!(st?.writable&&!dgDrawerBusy&&!dgGraphicBusy&&!rundownProblem&&!rehearsalSafe()&&!foreign);
    list.forEach(d=>{
      const isLive=!!(prog&&prog.kind==='deck'&&prog.id===d.id);
      const row=dgEl('div','dg-drawer-item'+(isLive?' is-live':''));
      const thumb=document.createElement('img');
      thumb.className='dg-drawer-thumb';
      thumb.alt='';
      thumb.loading='lazy';
      thumb.src='./api/show/decks/'+encodeURIComponent(d.id)+'/1.jpg';
      thumb.onerror=()=>{thumb.style.visibility='hidden';};
      const meta=dgEl('div','dg-drawer-item-meta');
      meta.append(dgEl('div','dg-drawer-item-title',d.title||'未命名文稿'));
      const pages=Number(d.pages)||1;
      const savedPage=dgLastPageOf(d.id,pages);
      const stamp=dgFmtDeckTime(d.created_at);
      const subParts=[pages+' 页'];
      if(stamp)subParts.push(stamp);
      if(!isLive&&savedPage>1)subParts.push('上次第 '+savedPage+' 页');
      meta.append(dgEl('div','dg-drawer-item-sub tabular',subParts.join(' · ')));
      const actions=dgEl('div','dg-drawer-item-actions');
      if(!isLive&&canTake&&savedPage>1){
        const p1=dgEl('button','dg-dock-btn dg-drawer-p1','从头');
        p1.type='button';p1.title='从第 1 页开始上屏';
        p1.onclick=()=>void dgDrawerPushDeck(d,1);
        actions.append(p1);
      }
      const btn=dgEl('button','dg-dock-btn dg-drawer-take'+(canTake&&!isLive?' is-primary':''),isLive?'播出中':(canTake?(savedPage>1?'续第'+savedPage+'页':'上屏'):'只读'));
      btn.type='button';
      if(isLive){btn.disabled=true;btn.classList.add('is-live-badge');}
      else if(!canTake){btn.disabled=true;btn.title=foreign?'另一场会议的资料正在上屏':'点上方「接管播控」后可上屏';}
      else{btn.onclick=()=>void dgDrawerPushDeck(d,savedPage);}
      actions.append(btn);
      row.append(thumb,meta,actions);
      host.append(row);
    });
  }
  async function dgLoadDrawerDecks(){
    if(dgDrawerLoading)return;
    dgDrawerLoading=true;dgDrawerError='';dgRenderDrawerList();
    const c=new AbortController(),tm=setTimeout(()=>c.abort(),8000);
    try{
      const token=dgTok();
      const r=await fetch('./api/show/decks',{cache:'no-store',redirect:'error',signal:c.signal,headers:token?{'X-Control-Token':token}:{}});
      if(!r.ok)throw Error(r.status===401?'请在已授权的编导台重试。':'HTTP '+r.status);
      const j=await r.json();
      const list=Array.isArray(j?.decks)?j.decks:(Array.isArray(j?.data?.decks)?j.data.decks:[]);
      dgDrawerDecks=list;
    }catch(err){
      dgDrawerError=err?.message||String(err);
    }finally{
      clearTimeout(tm);
      dgDrawerLoading=false;dgRenderDrawerList();
    }
  }
  // #975: only a real stage ACK for this revision counts as on-screen. A
  // 200 reply with degraded/no-ack is submitted-but-unconfirmed and must not
  // be reported as success or retried automatically.
  function dgOutputConfirmed(reply){
    return reply?.degraded===false&&reply.ack?.acked===true&&reply.ack?.delivered===true&&!reply.ack?.error;
  }
  function dgTakeUnconfirmed(reply){
    if(reply?.stage_online===false||reply?.ack?.delivered===false)return '大屏离线或未送达';
    return String(reply?.ack?.error||'主舞台未确认当前画面').replace(/[。.!！\s]+$/,'');
  }
  async function dgDrawerPushDeck(d,startPage=1){
    if(dgDrawerBusy||!d?.id)return;
    const s=KunyuRehearsal.state||{},st=authority();
    if(!st?.writable||rundownProblem||rehearsalSafe())return;
    const total=Number(d.pages)||1;
    const page=Math.max(1,Math.min(total,Number(startPage)||1));
    dgDrawerBusy=true;text('dgDrawerStatus','正在推上第 '+page+' 页…');dgRenderDrawerList();dgSyncDrawerNow();
    try{
      const payload={compose_deck_preview:true,id:d.id,kind:'deck',source:'slides',layout:'full',page,pages:total,title:d.title||'演示文稿',text:d.title||'演示文稿'};
      const pRes=await checkedOutput('graphic_preview',payload,s,st.leaseId,()=>!rehearsalSafe()&&!rundownProblem);
      const nextState=pRes?.state||KunyuRehearsal.state||s;
      const preview=nextState.graphic?.preview;
      if(!preview)throw Error('未生成待播文稿');
      const guard=typeof graphicTakeGuard==='function'?graphicTakeGuard(nextState,preview):{};
      const receipt=await checkedOutput('graphic_take',guard,nextState,st.leaseId,()=>!rehearsalSafe()&&!rundownProblem);
      dgSaveDeckPage(d.id,page);
      await KunyuRehearsal.freshState?.().catch(()=>{});
      if(!dgOutputConfirmed(receipt)){
        text('dgDrawerStatus','文稿已提交，大屏未确认：'+dgTakeUnconfirmed(receipt)+'。请核对大屏后再决定是否重投');
        try{note('文稿已提交，大屏未确认','error');}catch(_){}
        return;
      }
      text('dgDrawerStatus','已上屏：'+(d.title||'演示文稿')+'（第 '+page+' 页）');
      try{note('文稿已上屏：'+(d.title||'演示文稿'),'stage');}catch(_){}
    }catch(err){
      const definite=Number.isInteger(err?.status)&&err.status>=400&&err.status<500;
      text('dgDrawerStatus',(definite?'上屏未生效：':'上屏结果未确认，请核对大屏：')+(err?.message||'请重试'));
      try{note(definite?'文稿上屏未生效':'文稿上屏结果未确认','error');}catch(_){}
    }finally{
      dgDrawerBusy=false;dgSyncDrawerNow();dgRenderDrawerList();sync();
    }
  }
  async function dgDrawerPushText(){
    const inp=$('dgDrawerTextInput');
    const raw=String(inp?.value||'').trim();
    if(dgDrawerBusy||!raw)return;
    const s=KunyuRehearsal.state||{},st=authority();
    if(!st?.writable||rundownProblem||rehearsalSafe())return;
    dgDrawerBusy=true;text('dgDrawerStatus','正在投字上屏…');dgSyncDrawerNow();
    try{
      const pageOpts=typeof graphicPageOptions==='function'?graphicPageOptions():{maxRows:6};
      const pages=typeof graphicPageCount==='function'?graphicPageCount(raw):1;
      const payload={text:raw,title:'屏幕资料',kind:'material',layout:'side',source:'console',page:1,pages,page_rows:pageOpts.maxRows,citations:[]};
      const pRes=await checkedOutput('graphic_preview',payload,s,st.leaseId,()=>!rehearsalSafe()&&!rundownProblem);
      const nextState=pRes?.state||KunyuRehearsal.state||s;
      const preview=nextState.graphic?.preview;
      if(!preview)throw Error('未生成待播资料');
      const receipt=await checkedOutput('graphic_take',{},nextState,st.leaseId,()=>!rehearsalSafe()&&!rundownProblem);
      await KunyuRehearsal.freshState?.().catch(()=>{});
      if(!dgOutputConfirmed(receipt)){
        text('dgDrawerStatus','文字已提交，大屏未确认：'+dgTakeUnconfirmed(receipt)+'。内容已保留，请核对大屏后再决定是否重投');
        try{note('文字已提交，大屏未确认','error');}catch(_){}
        return;
      }
      text('dgDrawerStatus','文字已上屏');
      try{note('资料已直接上屏','stage');}catch(_){}
    }catch(err){
      const definite=Number.isInteger(err?.status)&&err.status>=400&&err.status<500;
      text('dgDrawerStatus',(definite?'投字未生效：':'投字结果未确认，请核对大屏：')+(err?.message||'请重试'));
      try{note(definite?'投字未生效':'投字结果未确认','error');}catch(_){}
    }finally{
      dgDrawerBusy=false;dgSyncDrawerNow();dgRenderDrawerList();sync();
    }
  }
  async function dgDrawerTakeControl(){
    const btn=$('dgDrawerTakeControl');
    if(btn)btn.disabled=true;
    text('dgDrawerStatus','正在接管播控…');
    try{
      const s=KunyuRehearsal.state||{},st=authority();
      const hasOther=!!(s?.lease?.actor&&!st?.writable);
      await (hasOther?KunyuRehearsal.takeover():KunyuRehearsal.acquire());
      await KunyuRehearsal.freshState?.().catch(()=>{});
      text('dgDrawerStatus','已接管播控，可直接上屏');
    }catch(err){
      text('dgDrawerStatus','接管未成功：'+(err?.message||'请重试'));
    }finally{
      if(btn)btn.disabled=false;
      dgSyncDrawerNow();dgRenderDrawerList();sync();
    }
  }
  function dgOpenDocsDrawer(){
    const drawer=$('dgQuickDocsDrawer'),bd=$('dgDocsDrawerBackdrop');
    if(!drawer)return dgSetView('docs');
    dgDrawerOpen=true;
    show('dgQuickDocsDrawer',true);show('dgDocsDrawerBackdrop',true);
    requestAnimationFrame(()=>{drawer.classList.add('is-open');bd?.classList.add('is-open');});
    text('dgDrawerStatus','');
    dgSyncDrawerNow();
    void dgLoadDrawerDecks();
    try{$('dgDrawerSearch')?.focus({preventScroll:true});}catch(_){}
  }
  function dgCloseDocsDrawer(){
    const drawer=$('dgQuickDocsDrawer'),bd=$('dgDocsDrawerBackdrop');
    if(!dgDrawerOpen&&(!drawer||drawer.hidden))return;
    dgDrawerOpen=false;
    drawer?.classList.remove('is-open');bd?.classList.remove('is-open');
    setTimeout(()=>{if(!dgDrawerOpen){show('dgQuickDocsDrawer',false);show('dgDocsDrawerBackdrop',false);}},200);
  }
  $('dgDrawerClose')?.addEventListener('click',dgCloseDocsDrawer);
  $('dgDocsDrawerBackdrop')?.addEventListener('click',dgCloseDocsDrawer);
  $('dgDrawerPrev')?.addEventListener('click',()=>void dgTurnGraphic(-1));
  $('dgDrawerNext')?.addEventListener('click',()=>void dgTurnGraphic(1));
  $('dgDrawerClear')?.addEventListener('click',()=>void dgClearGraphic());
  $('dgDrawerSearch')?.addEventListener('input',e=>{dgDrawerQuery=e.target.value||'';dgRenderDrawerList();});
  $('dgDrawerManageAll')?.addEventListener('click',()=>{dgCloseDocsDrawer();dgSetView('docs');});
  desk.querySelectorAll('[data-dg-drawer-tab]').forEach(b=>b.addEventListener('click',()=>dgSetDrawerTab(b.dataset.dgDrawerTab)));
  $('dgDrawerTakeControl')?.addEventListener('click',()=>void dgDrawerTakeControl());
  $('dgDrawerTextInput')?.addEventListener('input',dgSyncDrawerTextBtn);
  $('dgDrawerTextClearInput')?.addEventListener('click',()=>{const i=$('dgDrawerTextInput');if(i){i.value='';dgSyncDrawerTextBtn();i.focus();}});
  $('dgDrawerTextPush')?.addEventListener('click',()=>void dgDrawerPushText());
  document.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&dgDrawerOpen){e.preventDefault();dgCloseDocsDrawer();return;}
    const tag=(e.target?.tagName||'').toLowerCase();
    if(['input','textarea','select'].includes(tag)||e.target?.isContentEditable||document.querySelector('dialog[open]'))return;
    if(e.metaKey||e.ctrlKey||e.altKey)return;
    const step=(e.key==='PageUp'||(dgDrawerOpen&&e.key==='ArrowLeft'))?-1:(e.key==='PageDown'||(dgDrawerOpen&&e.key==='ArrowRight'))?1:0;
    if(!step||dgView!=='stage')return;
    const s=KunyuRehearsal.state||{},st=authority(),prog=s.graphic?.program;
    if(!st?.writable||dgGraphicBusy||rundownProblem||rehearsalSafe()||!prog||!['material','deck'].includes(prog.kind))return;
    const pages=Number(prog.pages)||1;
    if(pages<=1)return;
    const cur=KunyuRehearsal?.plannedProgramPage?.()||Number(prog.page)||1;
    if((step<0&&cur<=1)||(step>0&&cur>=pages))return;
    e.preventDefault();
    void dgTurnGraphic(step);
  });

  $('guideNewMeeting').onclick=async()=>{
    if(full||busy)return;
    busy=true;pending='正在准备下一场…';recovery='';sync();
    try{
      protect(null);opened=null;heldAudience=null;endingMeeting=false;
      phase='idle';step=selected()?'ready':'preview';cursor=0;
      resetOpeningProbe();
      await readOnly();
      if(typeof agendaBoard?.refresh==='function')await agendaBoard.refresh().catch(()=>null);
      pending='';
    }catch(_){
      recovery='刷新状态失败，请重试。';
    }finally{
      busy=false;sync();
    }
  };
  $('guideCopyMinutes').onclick=async()=>{
    const href=agendaBoard?.guideView?.().minutes||$('guideMinutes').getAttribute('href');
    if(!href)return;
    const url=new URL(href,location.href).href;
    let ok=false;
    try{if(navigator.clipboard?.writeText){await navigator.clipboard.writeText(url);ok=true;}}catch(_){}
    if(!ok){
      try{
        const field=document.createElement('textarea');
        field.value=url;field.setAttribute('readonly','');field.style.position='fixed';field.style.opacity='0';
        document.body.append(field);field.select();ok=document.execCommand('copy');field.remove();
      }catch(_){ok=false;}
    }
    const btn=$('guideCopyMinutes');
    if(!btn)return;
    btn.textContent=ok?'已复制链接':'请手动复制地址栏';
    clearTimeout(endCopyTimer);
    endCopyTimer=setTimeout(()=>{if(btn.isConnected)btn.textContent=btn.dataset.label||'复制纪要链接';},1800);
  };
  async function readOnly(continueRead=()=>true,force=false){
    // 只读状态核对：三路并行 + 上限 3s，避免某个只读请求卡住把按钮长期锁在“请稍候”。
    const limit=(p,ms=3000)=>Promise.race([
      Promise.resolve(p),
      new Promise((_,reject)=>setTimeout(()=>reject(new Error('状态读取超时，请重试。')),ms)),
    ]);
    await Promise.all([
      limit(KunyuRehearsal.freshState()),
      limit(agendaBoard?.refresh?.()),
      limit(force?window.KunyuDirectorMeetingReturn?.refresh?.(true):
        window.KunyuDirectorMeetingReturn?.refresh?.()),
    ]);
    if(continueRead())sync();
  }
  function scheduleOpeningSettle(){
    if(!openGuard||!opened||replacement)return;
    const now=performance.now();
    if(!openingSettleSince)openingSettleSince=now;
    if(now-openingSettleSince>=OPENING_SETTLE_LIMIT){
      replacement=true;
      recovery='未能载入本场环节。请确认当前会议，不会重复开场。';
      return;
    }
    if(openingSettleTimer||full||busy||document.hidden)return;
    const delay=Math.max(150,Math.min(800,OPENING_SETTLE_LIMIT-(now-openingSettleSince)));
    openingSettleTimer=setTimeout(async()=>{
      openingSettleTimer=0;
      if(!openGuard||!opened||replacement||full||busy||document.hidden)return;
      if(performance.now()-openingSettleSince>=OPENING_SETTLE_LIMIT){
        replacement=true;
        recovery='未能载入本场环节。请确认当前会议，不会重复开场。';
        sync();
        return;
      }
      if(syncBusy||loading||openingCheck){
        openingSettleTimer=setTimeout(()=>{openingSettleTimer=0;sync();},300);
        return;
      }
      syncBusy=true;
      try{await readOnly(()=>true,true);}catch(_){}
      finally{syncBusy=false;sync();}
    },delay);
  }
  async function checkOpeningService(){
    if(busy||loading)return;
    const attempt={part:'state',slow:false,abort:new AbortController(),until:performance.now()+OPENING_CHECK_LIMIT};
    openingCheck=attempt;openingCheckIssue='';availability=null;availabilityReason='';availabilityDetail='';
    busy=true;pending='';sync();
    const timedOut='本次检查未及时收到回应。可重试，不会启动会议。';
    const fail='未能确认开会服务。请检查连接后重试。';
    const finish=issue=>{
      clearTimeout(slowTimer);clearTimeout(deadlineTimer);
      if(openingCheck!==attempt)return;
      openingCheck=null;openingCheckIssue=issue;busy=false;sync();
    };
    const slowTimer=setTimeout(()=>{
      if(checkingOpening(attempt)){attempt.slow=true;sync();}
    },1200);
    const deadlineTimer=setTimeout(()=>{
      if(openingCheck!==attempt)return;
      attempt.abort.abort();finish(timedOut);
    },OPENING_CHECK_LIMIT);
    let issue='';
    try{
      // freshState can share an existing poll. A read-only deadline retires
      // this attempt, never aborts state updates other controls depend on.
      await readOnly(()=>checkingOpening(attempt));
      if(!checkingOpening(attempt))return;
      attempt.part='service';sync();
      if(autoOpening)autoOpening.tries=2;
      await capability(attempt);
    }catch(_){issue=fail;}
    finally{
      if(openingCheck===attempt)finish(checkingOpening(attempt)?issue:timedOut);
    }
  }
  async function inspectOpening(){
    const guard=openGuard;
    if(!guard)return;
    const token=window.KunyuControlToken?.get()||'';
    const query=new URLSearchParams({rundown_id:guard.rundown_id,
      plan_version:String(guard.plan_version),plan_sha256:guard.plan_sha256});
    if(!guard.attempt_id){
      replacement=true;
      recovery='原开场回执缺少核对编号。请确认当前会议，不会重复开场。';
      return;
    }
    let result;
    try{
      result=await fetch(api+'?'+query,{cache:'no-store',redirect:'error',signal:AbortSignal.timeout(3500),
        headers:{...(token?{'X-Control-Token':token}:{}),'X-Show-Attempt':guard.attempt_id}});
    }catch(_){recovery='未能核对开会结果，请检查连接后重试。';return;}
    if(openGuard!==guard)return;
    if(!result.ok){recovery='未能核对开会结果，请检查连接后重试。';return;}
    let data;
    try{data=(await result.json())?.data;}
    catch(_){recovery='未能核对开会结果，请检查连接后重试。';return;}
    if(openGuard!==guard)return;
    if(data?.state==='declined'){
      protect(null);resetOpeningProbe();
      recovery=data.reason==='plan_changed'?'节目单已变化，请重新核对。':
        data.reason==='voice_service_unavailable'?TTS_UNAVAILABLE_COPY+' 本次未开会。':'还没开始，可以放心修改。';
    }else if(data?.state==='changed'){replacement=true;recovery='原开场回执已不属于当前场次。';}
    else if(data?.state==='unknown'){
      replacement=true;recovery='未找到这次开场的回执。请确认当前会议，不会重复开场。';
    }else if(data?.state==='started'&&matchesOpening(data,guard)){
      clearTimeout(openingSettleTimer);openingSettleTimer=0;openingSettleSince=0;
      opened=data;await readOnly();
    }else if(data?.state==='pending'){recovery='仍在核对开会结果，请稍后重试。';}
    else{replacement=true;recovery='未能确认这次开场的结果。请确认当前会议，不会重复开场。';}
  }
  async function acceptCurrent(){
    if(!replacement||!openGuard)return;
    busy=true;sync();
    try{
      if(!await KunyuDialog.ask('切到当前会议？','只重新读取当前会议，不会重发之前的开场。','查看当前会议',{cancelLabel:'继续核对'}))return;
      await readOnly();
      if(!authority().connected||authority().lastError||phase==='unknown'||phase==='uncertain'){
        recovery='还没确认当前会议，请重试。';return;
      }
      protect(null);replacement=false;opened=null;resetOpeningProbe();
      step='preview';cursor=0;recovery='';pending='';
    }catch(_){recovery='还没确认当前会议，请重试。';}
    finally{busy=false;sync();}
  }
  const matchesOpening=(data,request)=>!!request&&data?.stage_confirmed===true&&!!data.meeting_key&&!!data.instance_id&&
    data.rundown_id===request.rundown_id&&data.plan_sha256===request.plan_sha256&&data.plan_version===request.plan_version;
  async function start(intent=null){
    const before=proof(authority(),KunyuRehearsal.state||{});
    if((intent?!audienceScope(intent):busy)||!same(before,availability)||openGuard||needsOpeningSample()){
      if(intent)releaseAudience(intent,'开场条件已改变，未开会。');return;
    }
    const confirmed=availability;
    // Without a positively established server-side input preset this entry never starts capture.
    const capture=confirmed.preferred==='server'&&confirmed.capture.includes('server')?'server':'none';
    const opening=playable()[0];
    const screen=mounted;
    const degradedStart=!!renderDegraded(KunyuRehearsal.state||{});
    const confirm=degradedStart?'渲染服务不可用，人物画面不可用。本次将以仅语音方式开会，观众看不到数字人画面。':
      screen?(capture==='server'?'本机画面已就绪。将按设置收音并播报开场。':'本机画面已就绪。本次仅播报，不收音。'):
      capture==='server'?
      '大屏已就绪，将使用已设置的会场收音并播报开场。':
      '大屏已就绪。本次仅播报，不收音。需要收音，请先到专业台设置。';
    const primary=$('guideNext');
    busy=true;pending=degradedStart?'渲染不可用，准备仅语音开场。':intent?'大屏已准备好，请确认开始。':'请确认开场方式。';recovery='';sync();
    let sent=false,cancelled=false;
    try{
      const openingReady=prewarmLine('opening',opening?.content);
      if(!intent&&!await KunyuDialog.ask((degradedStart?'仅语音开始会议：':'开始会议：')+title(opening)+'？',
        confirm,degradedStart?'仅语音继续':'确认开始',{cancelLabel:'暂不开会'})){
        cancelled=true;pending='';
        if(!intent)abortPrewarm('opening');
        return;
      }
      if(opening?.content?.trim()){
        pending='正在准备开场语音…';sync();
        const resumeIntent=pauseAudienceDeadline(intent);
        try{await openingReady;}
        finally{if(resumeIntent)resumeIntent();}
        if(intent&&audienceIntent!==intent)return;
      }
      pending='正在确认开场，勿重复点击。';sync();
      await readOnly();
      if(intent&&audienceIntent!==intent)return;
      if(intent&&!audienceReceipt(intent,KunyuRehearsal.state||{})&&!await reconfirmAudienceReceipt(intent))
        throw Error('节目单或画面状态有变化，请重新检查。');
      if(intent&&audienceIntent!==intent)return;
      if(full||screen!==mounted||step!=='ready'||phase!=='idle'||needsOpeningSample()||(intent&&!audienceReceipt(intent,KunyuRehearsal.state||{}))||!same(before,proof(authority(),KunyuRehearsal.state||{})))
        throw Error('节目单或画面状态有变化，请重新检查。');
      // Do not obtain a new ticket after the user confirmed. A different primary
      // display could connect without a show revision change in the meantime.
      const posted={...before,plan_sha256:confirmed.storedHash,capture,plan_version:confirmed.plan_version,start_token:confirmed.start_token};
      protect({rundown_id:before.rundown_id,plan_sha256:confirmed.storedHash,plan_version:confirmed.plan_version,
        attempt_id:confirmed.attempt_id,since:Date.now()});
      sent=true;
      if(intent){intent.sent=true;clearTimeout(intent.timer);}
      const report=await KunyuRehearsal.post(api,posted,{timeout:30000});
      if(!matchesOpening(report,posted))throw Error('尚未确认开场。');
      try{if(rundownId)window.KunyuMeetingSession?.markStarted?.(localStorage,rundownId);}catch(_){/* 隐私模式 */}
      clearTimeout(openingSettleTimer);openingSettleTimer=0;openingSettleSince=0;
      opened=report;if(intent&&intent.target)heldAudience=intent.target;
      if(intent&&audienceIntent!==intent)return;
      // The current cue can arrive one read after an acknowledged opening.
      // This one-time focus request is only for this tab's accepted action.
      if(focusAvailable())openingFocus={...report,cueId:opening?.id,until:performance.now()+10000};
      await readOnly();
      if(!onAir())pending='正在等待会议状态确认。';
    }catch(err){
      if(intent&&audienceIntent!==intent)return;
      if(!sent||[400,401,403,404,405,422].includes(err.status)){
        if(sent)protect(null);
        pending=sent?'没有开会。请检查权限和画面后重试。':err.message;
      }else pending='尚未确认开场。下一步只核对，不重复开始。';
    }finally{
      if(intent){clearTimeout(intent.timer);if(audienceIntent!==intent)return;audienceIntent=null;}
      busy=false;sync();
      // Dialog dismissal happens while the primary is still disabled. Restore
      // focus after rendering, but never steal it from a deliberate new target.
      if(cancelled&&!full&&focusAvailable()&&!primary.hidden&&!primary.disabled)primary.focus({preventScroll:true});
    }
  }
  // A read-only refresh may turn into a stage write while the button is
  // held. Bind a pointer/keyboard gesture to the action and its actual cue.
  let pointerPress=null,keyPress=null,nextPrewarmTimer=0,nextPrepToken=0;
  const NEXT_TEXT_MAX=4000;
  function nextTextLength(value){return Array.from(value||'').length}
  function nextTextClamp(value){
    const chars=Array.from(value||'');
    return chars.length>NEXT_TEXT_MAX?{value:chars.slice(0,NEXT_TEXT_MAX).join(''),trimmed:true}:{value:chars.join(''),trimmed:false};
  }
  function syncNextLimit(enforce=false){
    const input=$('guideNextInput'),status=$('guideNextStatus');
    if(!input)return false;
    let over=0;
    if(enforce){
      const before=nextTextLength(input.value),clamped=nextTextClamp(input.value);
      if(clamped.trimmed){
        over=before-NEXT_TEXT_MAX;
        const start=input.selectionStart,end=input.selectionEnd;
        input.value=clamped.value;
        if(Number.isInteger(start)&&Number.isInteger(end)){
          try{input.setSelectionRange(Math.min(start,clamped.value.length),Math.min(end,clamped.value.length))}catch(_){}
        }
      }
    }
    const len=nextTextLength(input.value);
    if(status){
      const msg=len>NEXT_TEXT_MAX?'下一环节台词最多 '+NEXT_TEXT_MAX+' 字，当前 '+len+' 字，请删减后再确认。':
        over>0?'下一环节台词最多 '+NEXT_TEXT_MAX+' 字，超出部分未保留。':'';
      if(msg||/^下一环节台词最多/.test(status.textContent||''))status.textContent=msg;
    }
    return over>0;
  }
  function scheduleNextPrewarm(delay){
    clearTimeout(nextPrewarmTimer);nextPrewarmTimer=0;
    abortPrewarm('advance');
    const text=String($('guideNextInput')?.value||'').trim();
    if(!text)return;
    nextPrewarmTimer=setTimeout(()=>{
      nextPrewarmTimer=0;
      const liveText=String($('guideNextInput')?.value||'').trim();
      if(liveText)void prewarmLine('advance',liveText);
    },delay);
  }
  function openNextPrep(view){
    const next=view?.next;
    const dialog=$('guideNextDialog');
    if(!next||!dialog)return false;
    nextPrepToken++;
    nextConfirmBusy=false;
    abortPrewarm('advance');
    pendingNextEdit={cue:next,...nextEditIdentity(view)};
    $('guideNextTitle').textContent='下一步：'+(next.title||'未命名环节');
    if(nextAiController)nextAiController.abort();
    nextAiController=null;
    $('guideNextInput').value=String(next.content||'');
    $('guideNextInput').oninput=event=>{
      if(event?.isComposing){scheduleNextPrewarm(500);return}
      syncNextLimit(true);scheduleNextPrewarm(500);
    };
    $('guideNextInput').oncompositionend=()=>{syncNextLimit(true);scheduleNextPrewarm(500)};
    $('guideNextStatus').textContent='';
    syncNextLimit(false);
    if($('guideNextAiStatus'))$('guideNextAiStatus').textContent='';
    setNextAiDisabled(false);
    $('guideNextConfirm').disabled=false;
    if(!dialog.open)dialog.showModal();
    scheduleNextPrewarm(0);
    try{$('guideNextInput').focus({preventScroll:true});}catch(_){}
    return true;
  }
  function closeNextPrep(){
    nextPrepToken++;
    nextConfirmBusy=false;
    clearTimeout(nextPrewarmTimer);nextPrewarmTimer=0;
    abortPrewarm('advance');
    if(nextAiController)nextAiController.abort();
    nextAiController=null;
    pendingNextEdit=null;
    const dialog=$('guideNextDialog');
    if(dialog?.open)dialog.close();
  }
  async function aiRewriteNextPrep(style){
    if(!pendingNextEdit||nextAiController||nextConfirmBusy)return;
    const textarea=$('guideNextInput'),spec=AI_STYLES[style];
    const status=$('guideNextAiStatus'),confirm=$('guideNextConfirm');
    const buttons=[...$('guideNextAiStyles').querySelectorAll('button')];
    if(!spec||!textarea||!status)return;
    const requestValue=textarea.value;
    const source=requestValue.trim(),title=String(pendingNextEdit.cue?.title||'').trim();
    if(!source&&!title){status.textContent='请先填写台词。';return;}
    const ctrl=new AbortController();nextAiController=ctrl;
    buttons.forEach(b=>{b.disabled=true;b.setAttribute('aria-busy',String(b.dataset.nextAi===style));});
    if(confirm)confirm.disabled=true;
    status.textContent='正在'+(source?'改写':'生成')+'（'+spec.label+'）…';
    let timedOut=false,phase='fetch';
    const deadline=setTimeout(()=>{timedOut=true;ctrl.abort();},35000);
    try{
      const headers={'Content-Type':'application/json'};
      try{const token=localStorage.getItem('kunyu_control_token_v1');if(token)headers['X-Control-Token']=token;}catch(_){}
      const resp=await fetch(new URL('api/programme/copy-assist',location.href),{method:'POST',
        credentials:'same-origin',mode:'same-origin',redirect:'error',headers,signal:ctrl.signal,
        body:JSON.stringify({field:'speech',mode:source?'polish':'generate',cue:title||'主持台词',text:source,brief:spec.brief})});
      if(nextAiController!==ctrl)return;
      const contentType=String(resp.headers?.get?.('content-type')||'').toLowerCase();
      if(resp.status!==200){
        let serverMessage='';
        try{
          if(contentType.includes('application/json')){
            const errBody=await resp.json();
            serverMessage=String(errBody?.message||errBody?.msg||'').trim();
          }
        }catch(_){}
        const plain={401:'请先在编导台授权。',403:'请从已授权的编导台入口重试。',429:'AI 正忙，请稍后重试。'}[resp.status];
        throw Error(serverMessage||plain||'AI 暂不可用，请稍后重试。');
      }
      phase='parse';
      if(!contentType.includes('application/json'))throw Error('响应格式异常，请稍后重试。');
      const data=await resp.json();
      if(nextAiController!==ctrl||nextConfirmBusy)return;
      phase='validate';
      const txt=typeof data?.text==='string'&&data.text.trim();
      if(!txt||[...txt].length>4000)throw Error(String(data?.message||'').trim()||'改写结果为空或过长，请重试。');
      if(textarea.value!==requestValue){
        status.textContent='台词已修改，未覆盖你的输入；可再次点击改写。';
      }else{
        textarea.value=txt;
        scheduleNextPrewarm(0);
        status.textContent='已生成改写（'+spec.label+'），可继续修改后点「确认并播报」。';
      }
    }catch(err){
      if(nextAiController!==ctrl)return;
      const raw=String(err?.message||'');
      const msg=timedOut||err?.name==='AbortError'?'等待超时，请重试。':
        phase==='fetch'&&(err?.name==='TypeError'||/Failed to fetch|NetworkError|Load failed|network error/i.test(raw))?
          '网络连接失败，请检查网络后重试。':
        /[\u4e00-\u9fff]/.test(raw)?raw:'AI 暂不可用，请稍后重试。';
      status.textContent='改写失败：'+msg;
    }finally{
      clearTimeout(deadline);
      if(nextAiController!==ctrl)return;
      nextAiController=null;
      buttons.forEach(b=>{b.disabled=nextConfirmBusy;b.removeAttribute('aria-busy');});
      if(confirm&&pendingNextEdit&&!nextConfirmBusy)confirm.disabled=false;
    }
  }
  function boundedWait(promise,ms){
    let timer=0;
    return Promise.race([
      promise.finally(()=>clearTimeout(timer)),
      new Promise(resolve=>{timer=setTimeout(()=>resolve(false),ms);})
    ]);
  }
  async function confirmNextPrep(){
    const pending=pendingNextEdit;
    if(!pending)return;
    const next=pending.cue, btn=$('guideNextConfirm'), status=$('guideNextStatus'), dialog=$('guideNextDialog');
    const token=nextPrepToken;
    if(btn?.disabled||nextConfirmBusy)return;
    // 用户点「确认并播报」是可信手势：先恢复被浏览器暂停/静音的大屏声音，
    // 后台回执依赖它；恢复失败时给出可操作提示，不再白等 2 秒报“未确认画面”。
    resumeLiveStageAudio();
    nextConfirmBusy=true;
    if(btn)btn.disabled=true;
    if(nextAiController){nextAiController.abort();nextAiController=null;}
    setNextAiDisabled(true);
    if(status)status.textContent='';
    const stale=()=>token!==nextPrepToken||pendingNextEdit!==pending||!dialog?.open;
    const contextStale=()=>!sameNextEdit(pending,agendaBoard?.guideView?.());
    const abandon=()=>{
      if(stale())return;
      closeNextPrep();
      recovery='会议或环节已变化，未保存也未播报。';
      sync();
    };
    try{
      if(contextStale()){abandon();return;}
      const text=$('guideNextInput').value;
      clearTimeout(nextPrewarmTimer);
      const ready=prewarmLine('advance',text);
      if(text!==String(next.content||'')){
        if(typeof saveGuideCueScriptLive!=='function')throw Error('无法保存台词。');
        const result=await saveGuideCueScriptLive(next.id,text,()=>!stale()&&!contextStale());
        if(stale())return;
        if(contextStale()){abandon();return;}
        if(!result?.ok){
          abortPrewarm('advance');
          if(status)status.textContent=result?.message||'台词未能保存，请重试。';
          return;
        }
      }
      if(String(text||'').trim()){
        if(status)status.textContent='正在准备本环节语音…';
        await boundedWait(ready,3000);
        if(stale())return;
        if(contextStale()){abandon();return;}
        if(status)status.textContent='';
      }
      const liveWin=liveStageWindow();
      if(liveWin){
        try{resumeLiveStageAudio();}catch(_){}
        await new Promise(resolve=>setTimeout(resolve,80));
        if(stageAudioPaused(liveWin)&&!stale()&&!contextStale()){
          if(status)status.textContent='大屏声音尚未播放：请到观众大屏点一下页面或「开启声音」后再试。';
          return;
        }
      }
      let fresh;
      try{fresh=await agendaBoard?.refresh?.();}catch(_){fresh=false;}
      if(stale())return;
      if(contextStale()){abandon();return;}
      if(fresh===false){
        if(status)status.textContent='网络中断，尚未播报；请恢复网络后重试。';
        return;
      }
      const view=agendaBoard?.guideView?.();
      if(stale())return;
      if(!sameNextEdit(pending,view)){abandon();return;}
      closeNextPrep();
      if(view?.action==='advance'&&view.next?.id===next.id&&view.cue?.id===pending.from_id){view.run?.();}
      else{recovery='台词已保存，请再点一次下一步。';sync();}
    }catch(err){
      if(stale())return;
      if(contextStale()){abandon();return;}
      abortPrewarm('advance');
      if(status)status.textContent=err?.message||'未能播报，请重试。';
    }finally{
      if(token===nextPrepToken){
        nextConfirmBusy=false;
        if(btn)btn.disabled=false;
        if(dialog?.open&&pendingNextEdit===pending)setNextAiDisabled(false);
      }
    }
  }
  function pressTarget(){
    const mode=document.body.dataset.guide;
    if(active==='audienceStart')return JSON.stringify([mode,active,rundownId,document.querySelector('#list [data-v=hostlink]')?.getAttribute('href'),authority().leaseId]);
    if(!['board','align','device','deviceSound','deviceAudioResume','deviceResume','deviceRetry','rbConnect','rbReconnect'].includes(active))return JSON.stringify([mode,active]);
    const v=agendaBoard?.guideView?.(),s=KunyuRehearsal.state;
    return JSON.stringify([mode,active,v?.action,v?.rundown,v?.cue?.id,v?.next?.id,
      s?.meeting?.instance_id,s?.meeting?.meeting_key,s?.revision,authority().leaseId]);
  }
  const rememberPress=()=>({target:pressTarget(),screen:mounted,track:['deviceSound','deviceAudioResume'].includes(active)?devicePlayer()?.track:
    active==='deviceResume'?pausedPicture()?.track:null,audio:active==='deviceAudioResume'?devicePlayer()?.audio:null,opening:active==='start'?availability:null,
    cue:document.body.dataset.guide==='local'?currentCue():null});
  document.addEventListener('click',event=>{
    if(!event.isTrusted||!onAir())return;
    const target=event.target?.closest?.('#guideNext,#guideNextConfirm,#list [data-a=advance]');
    if(target)resumeLiveStageAudio();
  },true);
  $('guideNext').addEventListener('pointerdown',event=>{
    if(event.isTrusted&&event.isPrimary&&event.button===0)pointerPress=rememberPress();
  });
  $('guideNext').addEventListener('pointercancel',()=>{pointerPress=null;});
  $('guideNext').addEventListener('keydown',event=>{
    if(!event.isTrusted||![' ','Enter'].includes(event.key))return;
    if(event.repeat){event.preventDefault();return;}
    keyPress=rememberPress();
  });
  $('guideNext').addEventListener('blur',()=>{keyPress=null;});
  function openStageWindow(event){
      // Pass the real gesture through: a synthetic click cannot open the
      // trusted window or use the existing one-shot connection handoff.
      const opened=$('rbStageOpen')?openLocalStage(event):false;
      if(!event.isTrusted||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
      if(opened){
        clearTimeout(stageOpenTimer);
        stageOpenUntil=performance.now()+10000;
        stageOpenTimer=setTimeout(sync,10050);
      }else if(!event.defaultPrevented){
        pending='大屏窗口未打开。请允许弹窗，或直接在投屏设备打开大屏。';
      }
      sync();
  }
  $('guideRemote').onclick=event=>{
    if(!event.isTrusted||full||busy||active!=='device'||mounted)return;
    sync();
    if(active==='device'&&!$('guideRemote').hidden)openStageWindow(event);
  };
  $('guideOpeningSkip').onclick=event=>{
    if(!event.isTrusted||full||busy||active!=='openingSample'||document.querySelector('dialog[open]'))return;
    sync();
    if(active!=='openingSample'||$('guideOpeningSkip').hidden)return;
    const focusStart=document.activeElement===$('guideOpeningSkip');
    openingSampleSkipped=true;settleSampleAction(focusStart);
  };
  $('guideNext').onclick=async event=>{
    const pointer=window.PointerEvent&&event.isTrusted&&(event.detail>0||!!event.pointerType);
    const press=pointer?pointerPress:keyPress;
    if(pointer)pointerPress=null;else keyPress=null;
    const old=active;
    if(full||busy||document.querySelector('dialog[open]'))return;
    sync();
    if(old!==active||$('guideNext').disabled)return;
    if(active==='start'&&(pointer||press)&&press?.opening!==availability){
      pending='开场条件刚更新。要开会，请再点一次。';sync();return;
    }
    if((press&&(press.target!==pressTarget()||press.screen!==mounted))||(pointer&&!press&&['board','audienceStart'].includes(active))){
      if(active==='board'||active==='align'){pending='环节状态已更新，请核对后再点。';sync();}
      return;
    }
    if(press?.cue&&press.cue!==currentCue())return;
    if(active==='explicitLoading')return;
    if(active==='explicitRetry')return window.KunyuExplicitPlan?.retry?.();
    if(active==='takeoverCurrent')return window.KunyuExplicitPlan?.continueCurrent?.();
    if(active==='audienceProof')return fixAudienceProof(event);
    if(active==='audienceStart')return beginAudience(event);
    if(active==='closeLocalFirst'&&event.isTrusted){$('localStageButton')?.click();return;}
    if(active==='example'){samplePlan=true;local('preview');beginAudition();return;}
    if(active==='retryImage'){retryImage();return;}
    if(active==='listen'){beginAudition();return;}
    if(active==='stopClip'){stopAudition();return;}
    if(active==='preview'){
      localUntil=performance.now()+400;local('preview',cursor+1);
      setTimeout(sync,405);return;
    }
    if(active==='switch')return acceptCurrent();
    // The last preview changes the same button to Finish. A native double
    // click can also be slower than the short touch/preview debounce.
    if(active==='ready'&&event.detail<=1)return selected()?local('ready'):$('guideEdit').click();
    if(active==='openingSample'&&event.isTrusted)return playSample(true);
    if(active==='stopOpeningSample'&&event.isTrusted){stopSample();settleSampleAction();return;}
    if(active==='acquiring'||active==='rbAcquire'||active==='leaseTakeover'){
      if(!event.isTrusted||busy)return;
      const takeover=active==='leaseTakeover';
      let expectedLease='';
      if(takeover){
        // Taking over another director's live control is destructive: the other
        // tab/user turns read-only immediately. Never do that on a single click.
        expectedLease=KunyuRehearsal.status().lease?.id||'';
        if(!expectedLease)return;
        if(!await KunyuDialog.ask('确认交接播控？',
          '另一位编导正在控制。接管后，对方将失去控制权并变为只读。请先与对方确认。',
          '确认接管',{cancelLabel:'取消'}))return;
        if(busy)return;
      }
      busy=true;pending='正在接管播控…';sync();
      try{
        if(takeover){
          // The warning described one specific lease. If control moved while
          // the dialog was open, do not silently take over the new holder.
          await KunyuRehearsal.freshState().catch(()=>null);
          const now=KunyuRehearsal.status();
          if(active!=='leaseTakeover'||(now.writable&&now.leaseId)){pending='';return;}
          if(!now.lease?.id||now.lease.id!==expectedLease){
            pending='播控已变化，未接管。请重新核对。';return;
          }
        }
        await (takeover?KunyuRehearsal.takeover():KunyuRehearsal.acquire());
        resetAcquireFailure();pending='';recovery='';
        // 接管成功进入受控状态：按既有约定自动连接数字人（舞台离线时等打开大屏后补连）。
        let linked=false;
        if(typeof window.KunyuDirectorConnectAvatar==='function'){
          try{linked=await window.KunyuDirectorConnectAvatar()}catch(_){linked=false}
        }
        if(!linked)note('已接管播控','stage');
      }catch(err){
        noteAcquireFailure(err);
        pending=displayCopy(err?.code==='lease_held'?'另一位编导正在控制':err?.message||'接管失败，请重试。');
      }
      finally{busy=false;sync();}
      return;
    }
    if(active==='start')return start();
    if(active==='home'){location.assign('./index.html');return;}
    if(active==='edit')return $('guideEdit').click();
    if(active==='retry')return syncCompact();
    if(active==='compare')return reviewCompact();
    if(active==='blocked')return;
    if(active==='panic'){if(rehearsalSafe())$('panic')?.click();return;}
    if(active==='sound'){if(KunyuRehearsal.state?.audio?.muted)document.querySelector('[data-output="舞台声音"]')?.click();return;}
    if(active==='black'){if(KunyuRehearsal.state?.program?.scene==='blackout')$('black')?.click();return;}
    if(active==='align'){
      // Never let the second tap advance, end or restore the live screen.
      localUntil=performance.now()+500;
      $('guideDetails').open=false;
      try{
        if(!agendaBoard?.guideView?.().align?.())pending='环节已变化，请再核对一次。';
      }catch(_){pending='没能切回当前环节，请重试。';}
      sync();focus();setTimeout(sync,505);
      return;
    }
    if(active==='speechRetry')return retryCurrentSpeech();
    if(active==='board'){
      const view=agendaBoard?.guideView?.(),instance=KunyuRehearsal.state?.meeting?.instance_id;
      if(document.body.dataset.guide==='live'&&view?.action==='advance'&&view.next){
        resumeLiveStageAudio();
        if(openNextPrep(view))return;
      }
      view?.run?.(()=>{
        const at=agendaBoard?.guideView?.();
        if(!full&&focusAvailable()&&instance&&instance===KunyuRehearsal.state?.meeting?.instance_id&&
           at?.action==='finish'&&at.cue?.id===view.cue?.id&&!$('guideNext').disabled)
          $('guideNext').focus({preventScroll:true});
      });
      return;
    }
    if(active==='deviceResume'){
      const p=pausedPicture();
      if(!event.isTrusted||!p||press&&p.track!==press.track)return;
      // Use the native playing handler in index: it alone decides whether
      // to restore the paired audio. Never issue a stage command here.
      localUntil=performance.now()+500;resumeFailed=null;
      try{p.video.play().catch(()=>{resumeFailed=p.track;sync();});}
      catch(_){resumeFailed=p.track;}
      sync();setTimeout(sync,250);setTimeout(sync,505);
      return;
    }
    if(active==='deviceAudioResume'){
      const p=devicePlayer();
      if(!event.isTrusted||!p?.audio||press&&p.audio!==press.audio)return;
      // Only resume the existing unmuted element. Do not grant an owner
      // override, change volume, reconnect the stage or auto-start a cue.
      localUntil=performance.now()+500;audioResumeFailed=null;
      const failed=()=>{if(devicePlayer()?.audio===p.audio){audioResumeFailed=p.track||p.audio;sync();}};
      try{p.audio.play().catch(failed);}catch(_){failed();}
      sync();setTimeout(sync,250);setTimeout(sync,505);
      return;
    }
    if(active==='deviceSound'){
      const p=devicePlayer();
      if(!event.isTrusted||!p?.unlock||press&&p.track!==press.track)return;
      // Stay in the trusted gesture stack. Use the stage's existing, visible
      // control so its server-mute, audio-owner and local-volume rules apply.
      localUntil=performance.now()+500;
      p.unlock.click();
      sync();setTimeout(sync,250);setTimeout(sync,505);
      return;
    }
    if(active==='deviceRetry'){
      const frame=mounted,prior=authority(),before=KunyuRehearsal.state;
      const src=frame?.getAttribute('src'),lease=prior.leaseId,revision=before?.revision;
      if(!event.isTrusted||!retryAllowed(prior,before)||!src)return;
      busy=true;pending='正在核对播控状态…';sync();
      try{
        const live=await KunyuRehearsal.freshState(),now=authority();
        if(!live||frame!==mounted||frame.getAttribute('src')!==src||now.leaseId!==lease||
          live.revision!==revision||!retryAllowed(now,live)||
          !['link','viewer'].includes(deviceIssue(live))){
          pending='播控状态已更新，未重新打开本机画面。';return;
        }
        pending='';resetOpeningProbe();clock=null;waitForDevice();
        // Re-open this receiver only, never send a stage or meeting command.
        frame.src=src;
      }catch(_){pending='未能核对播控状态，本机画面未重开。';}
      finally{busy=false;sync();}
      return;
    }
    if(active==='device'){
      const button=$('localStageButton');
      if(!button||button.disabled||button.hidden||mounted)return;
      busy=true;pending='正在本页打开画面…';sync();
      try{await button.onclick();}
      finally{
        busy=false;pending=mounted||active!=='device'?'':'画面未打开，请核对连接后重试。';
        localUntil=performance.now()+500;sync();setTimeout(sync,505);
        if(mounted)window.scrollTo({top:0});
      }
      return;
    }
    if(active==='rbStageOpen')return openStageWindow(event);
    if(active.startsWith('rb')){
      if(mounted&&['rbConnect','rbReconnect'].includes(active)){
        localUntil=performance.now()+500;setTimeout(sync,505);
      }
      $(active)?.click();return;
    }
    if(active==='availability')return checkOpeningService();
    if(active==='check'||active==='review'||active==='syncing'||active==='continue'){
      busy=true;pending='正在核对状态，请稍候…';sync();
      try{await readOnly();pending='';if(old==='review')await inspectOpening();}
      catch(_){pending='暂时无法核对，请检查连接后重试。';}
      finally{busy=false;sync();}
    }
  };
  /* ==========================================================================
     系统诊断 / 事件日志 / 上线预检（从完整编导台迁入，按原型「纸面演播室」排版）
     只读取同一组接口，播控写入仍走既有命令通道。
     ========================================================================== */
  const DG_ACTION_LABELS={
    lease_acquire:'接管播控',lease_takeover:'交接控制',lease_renew:'续约',lease_release:'交还控制',
    preview_set:'应用到待播',take:'上屏',rollback:'回切',program_set:'切换节目',panic:'安全画面',recover:'恢复直播',
    audio_set:'声音开关',captions_set:'字幕',display_set:'大屏',record_start:'开始录制',record_stop:'停止录制',
    avatar_start:'连接画面',avatar_stop:'断开画面',avatar_reconnect:'重连画面',graphic_take:'资料上屏',
    graphic_preview:'资料预览',graphic_clear:'清屏',say_text:'播报',interrupt:'打断',
    rundown_take:'切换环节',rundown_advance:'推进环节',rundown_start:'开始会议',rundown_end:'结束会议',
    meeting_end_reset:'结束会议',end_with_stage:'结束会议',stage_audio_play:'语音提醒',stage_audio_stop:'停止提醒',
    graphic_scene:'资料上屏',graphic_show:'资料展示',graphic_hide:'收起资料',avatar_ready:'画面就绪',
    tts_degrade:'语音降级',tts_fallback:'语音切兜底',tts_voice_switch:'音色审批',
    lease_resume:'恢复控场',lease_expire:'租约过期',graphic_clear_all:'清屏',
    stage_reconnect:'重连舞台',meeting_start:'开始会议',caption_set:'字幕',
    voice_switch:'切换音色',avatar_switch:'切换形象'
  };
  let dgView='stage';
  let dgDiagTimer=0,dgAgeTimer=0,dgMinutesTimer=0,dgMeetingTimer=0,dgLogsTimer=0,dgPfTimer=0;
  let dgDiagBusy=false,dgDiagMetrics=null,dgDiagNpuSel=null;
  let dgDiagHistory={cpu:[],memory:[],disk:[]};
  let dgLogsItems=[],dgLogsFilter='all',dgLogsQuery='',dgLogsBusy=false,dgLogsError='';
  let dgPfData=null,dgPfChecks=[],dgPfBusy=false,dgPfSeq=0;
  const dgEl=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;};
  const dgTok=()=>(window.KunyuControlToken?.get?.()||'');
  async function dgRead(path,timeout=8000){
    const c=new AbortController(),tm=setTimeout(()=>c.abort(),timeout);
    try{
      const token=dgTok();
      const r=await fetch(path,{cache:'no-store',redirect:'error',signal:c.signal,headers:token?{'X-Control-Token':token}:{}});
      if(!r.ok)throw Error(r.status===401?'请在已授权的编导台重试。':'HTTP '+r.status);
      const j=await r.json();
      return j?.data;
    }finally{clearTimeout(tm)}
  }
  function dgAgeText(ms){
    if(!Number.isFinite(ms))return '—';
    if(ms<4000)return '刚刚';
    if(ms<60000)return Math.round(ms/1000)+' 秒前';
    return Math.round(ms/60000)+' 分钟前';
  }
  const dgTimeFmt=(()=>{try{return new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});}catch(_){return null;}})();
  function dgClockText(d){const t=d instanceof Date?d:new Date(d);if(isNaN(t.getTime()))return '—';if(dgTimeFmt){try{return dgTimeFmt.format(t);}catch(_){}}return [t.getHours(),t.getMinutes(),t.getSeconds()].map(v=>String(v).padStart(2,'0')).join(':');}
  function dgShortActor(a){const raw=String(a||'').trim();if(!raw)return '—';const m=raw.match(/^console-next-([a-z0-9]{4,})$/i);if(m)return m[1];return raw.length>14?raw.slice(-10):raw;}
  function dgSpark(kind,value){
    const h=dgDiagHistory[kind]||(dgDiagHistory[kind]=[]);
    if(Number.isFinite(value))h.push(value);
    if(h.length>16)h.shift();
    const bar=desk.querySelector(`[data-kpi-bar="${kind}"]`),fill=desk.querySelector(`[data-kpi-fill="${kind}"]`);
    const path=desk.querySelector(`[data-spark="${kind}"]`),dot=desk.querySelector(`[data-spark-dot="${kind}"]`);
    const svg=path?.closest('svg');
    const pct=Number.isFinite(value)?Math.max(0,Math.min(100,value)):0;
    if(fill)fill.style.width=pct+'%';
    const multi=h.length>=4;
    if(bar)bar.hidden=multi;
    if(svg)svg.style.display=multi?'':'none';
    if(!path||!multi)return;
    const vals=h,max=Math.max(...vals),min=Math.min(...vals),span=Math.max(2,max-min);
    const coords=vals.map((v,i)=>{const x=2+(64*(i/Math.max(1,vals.length-1))),y=22-(18*((v-min)/span));return [x,y];});
    path.setAttribute('d',coords.map((p,i)=>(i?'L':'M')+p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' '));
    if(dot&&coords.length){dot.setAttribute('cx',coords.at(-1)[0].toFixed(1));dot.setAttribute('cy',coords.at(-1)[1].toFixed(1));}
  }
  function dgDiagBadgeFromMetrics(data){
    const links=Array.isArray(data?.links)?data.links:[];
    const cards=Array.isArray(data?.server?.npu?.cards)?data.server.npu.cards:[];
    let n=links.filter(l=>l.status!=='up').length;
    n+=cards.filter(c=>String(c.health||'').toUpperCase()!=='OK'||(Number(c.hbm_percent)>=85)||(Number(c.temp_c)>=75)).length;
    const b=$('dgNavDiagBadge');
    if(b){b.hidden=!n;b.textContent=n?String(n):'';b.classList.toggle('is-alert',!!n);}
  }
  function dgApplyKpi(elId,val,percent,warn,bad){
    const el=$(elId),card=el?.closest('.kpi-card');
    if(el)el.textContent=Number.isFinite(percent)?Math.round(percent)+'%':'—';
    if(card)card.classList.toggle('is-alert',Number.isFinite(percent)&&percent>=(bad||100));
    dgSpark(elId==='dgKpiCpu'?'cpu':elId==='dgKpiMemory'?'memory':'disk',Number.isFinite(percent)?percent:null);
    return percent;
  }
  function dgNpuDetail(cards,idx){
    const box=$('dgNpuDetail');if(!box)return;
    const c=cards[idx];if(!c){box.textContent='等待设备读数…';return;}
    box.replaceChildren();
    const name=dgEl('span','npu-detail-name',`卡 ${c.id??idx} · ${c.name||'NPU'}`);
    const strong=dgEl('strong','npu-detail-metrics tabular',`${Number.isFinite(c.hbm_percent)?Math.round(c.hbm_percent)+'%':'—'} 显存 · ${Number.isFinite(c.temp_c)?Math.round(c.temp_c)+'°C':'—'} · ${Number.isFinite(c.power_w)?Math.round(c.power_w)+' W':'—'} · ${c.health||'—'}`);
    box.append(name,strong);
  }
  function dgRenderNpu(npu){
    const grid=$('dgNpuGrid'),meta=$('dgNpuMeta');if(!grid)return;
    const cards=Array.isArray(npu?.cards)?npu.cards:[];
    grid.replaceChildren();
    if(!cards.length){
      grid.append(dgEl('div','npu-empty',npu?.loading?'正在读取设备…':'暂无设备读数'));
      if(meta)meta.textContent='';dgNpuDetail([],0);return;
    }
    const hbmOf=c=>Number(c.hbm_percent)||0,tempOf=c=>Number(c.temp_c)||0;
    const hbmAlert=cards.slice().sort((a,b)=>hbmOf(b)-hbmOf(a)).find(c=>hbmOf(c)>=85);
    const hotAlert=cards.slice().sort((a,b)=>tempOf(b)-tempOf(a)).find(c=>tempOf(c)>=75);
    if(dgDiagNpuSel===null||!cards.some(c=>c.id===dgDiagNpuSel))dgDiagNpuSel=(hbmAlert||hotAlert||cards[0]).id;
    const maxHbm=Math.max(...cards.map(hbmOf));
    const npuTitle=$('dgNpuTitle');if(npuTitle)npuTitle.textContent=`NPU 算力 · ${cards.length} 卡`;
    if(meta){
      if(hbmAlert){meta.textContent=`卡 ${hbmAlert.id} 显存告警`;meta.style.color='var(--dg-red-ink)';meta.style.fontWeight='600';}
      else if(hotAlert){meta.textContent=`卡 ${hotAlert.id} 温度告警`;meta.style.color='var(--dg-red-ink)';meta.style.fontWeight='600';}
      else{meta.textContent=`最高显存 ${Math.round(maxHbm)}%`;meta.style.color='';meta.style.fontWeight='';}
    }
    cards.forEach((c,idx)=>{
      const hbm=hbmOf(c),temp=tempOf(c),health=String(c.health||'');
      const crit=(hbm>=85)||(temp>=75)||(!!health&&health.toUpperCase()!=='OK');
      const tile=dgEl('button','npu-tile'+(crit?' is-crit':'')+(c.id===dgDiagNpuSel?' selected':''));
      tile.type='button';tile.dataset.dgNpu=c.id??idx;
      const top=dgEl('div','npu-top');
      const name=dgEl('span','npu-name',`卡 ${c.id??idx}`);
      if(crit)name.append(' ',dgEl('span','npu-flag',hbm>=85?'高显存':temp>=75?'过热':'异常'));
      top.append(name,dgEl('span','npu-temp',Number.isFinite(c.temp_c)?Math.round(c.temp_c)+'°C':'—'));
      const mk=(label,pct,cls)=>{
        const line=dgEl('div','npu-line');
        const track=dgEl('div','bar-track');const fill=dgEl('div','bar-fill'+(cls?' '+cls:''));fill.style.width=Math.max(0,Math.min(100,Number.isFinite(pct)?pct:0))+'%';track.append(fill);
        const val=dgEl('span','pct'+(cls?' '+cls:''),Number.isFinite(pct)?Math.round(pct)+'%':'—');
        line.append(dgEl('span','npu-line-label',label),track,val);return line;
      };
      tile.append(top,mk('显存',Number(c.hbm_percent),'vram'),mk('算力',Number(c.aicore_percent),'compute'));
      tile.addEventListener('click',()=>{dgDiagNpuSel=c.id;grid.querySelectorAll('.npu-tile').forEach(t=>t.classList.toggle('selected',t===tile));dgNpuDetail(cards,cards.findIndex(x=>x.id===c.id));});
      grid.append(tile);
    });
    dgNpuDetail(cards,cards.findIndex(x=>x.id===dgDiagNpuSel));
  }
  function dgRenderMetrics(data,error){
    dgDiagMetrics=data||null;
    const server=data?.server||{};
    const cpu=Number.isFinite(server.cpu?.percent)?server.cpu.percent:null;
    const mem=Number.isFinite(server.memory?.percent)?server.memory.percent:null;
    const disk=Number.isFinite(server.disk?.percent)?server.disk.percent:null;
    dgApplyKpi('dgKpiCpu',null,cpu,70,90);
    dgApplyKpi('dgKpiMemory',null,mem,80,92);
    dgApplyKpi('dgKpiDisk',null,disk,85,90);
    const links=Array.isArray(data?.links)?data.links:[];
    const svcNames={app:'控制面',render:'舞台渲染',tts:'TTS 语音',asr:'ASR 转写',llm:'LLM 大模型'};
    const svc=$('dgSvcList');
    if(svc){
      svc.replaceChildren();
      if(!links.length){svc.append(dgEl('div','svc-row',data?'暂无探活结果':'监控数据不可用'));}
      else{
        links.forEach(l=>{
          const down=l.status==='down';
          const row=dgEl('div','svc-row'+(down?' is-err':''));
          const name=dgEl('span','svc-name');
          const dot=dgEl('span','svc-dot '+(l.status==='up'?'ok':down?'err':'idle'));
          name.append(dot,dgEl('span','',svcNames[l.key]||l.name||'—'));
          const states={up:'在线',down:'未连接',degraded:'待命'};
          const status=dgEl('span','svc-status',states[l.status]||'待命');
          const tip=[l.hint,l.name,l.detail,Number.isFinite(l.latency_ms)?Math.round(l.latency_ms)+' ms':''].filter(Boolean).join(' · ');
          if(tip)row.title=tip;
          row.append(name,status);svc.append(row);
        });
      }
    }
    const up=links.filter(l=>l.status==='up').length;
    const down=links.filter(l=>l.status==='down').length;
    const rest=links.length-up-down;
    const svcMeta=$('dgSvcMeta');
    if(svcMeta){
      svcMeta.textContent=links.length?[up?`${up} 在线`:'',rest?`${rest} 待命`:'',down?`${down} 未连`:''].filter(Boolean).join(' · '):(error?'不可用':'—');
    }
    const videoEl=$('dgVideoList'),videoMeta=$('dgVideoMeta');
    if(videoEl){
      const rtc=data?.webrtc,client=rtc?.client;
      const fresh=client&&(client.age_sec==null||client.age_sec<=20)?client:null;
      const peer=rtc?.peers?.[0]?.video;
      const num=(v,unit)=>Number.isFinite(v)?`${Math.round(v*10)/10}${unit}`:'—';
      videoEl.replaceChildren();
      if(fresh||peer){
        const items=[
          ['接收帧率',num(fresh?.video?.fps??peer?.fps,' fps')],
          ['视频码率',num(fresh?.video_kbps??peer?.kbps,' kbps')],
          ['往返延迟',num(fresh?.rtt_ms,' ms')],
          ['网络抖动',num(fresh?.video?.jitter_ms,' ms')],
        ];
        items.forEach(([label,val])=>{
          const row=dgEl('div','svc-row');
          row.append(dgEl('span','svc-name',label),dgEl('span','svc-status tabular',val));
          videoEl.append(row);
        });
        if(videoMeta)videoMeta.textContent='已连接';
      }else{
        videoEl.append(dgEl('div','svc-row dg-video-empty',error?'监控数据不可用':'等待观看端连接'));
        if(videoMeta)videoMeta.textContent=error?'不可用':'待连接';
      }
    }
    const npu=server.npu;dgRenderNpu(npu);
    const cards=Array.isArray(npu?.cards)?npu.cards:[];
    const diagMeta=$('dgDiagMeta');
    if(diagMeta)diagMeta.textContent=(error||!data)?'监控数据不可用，稍后自动重试。':
      `只看异常：${links.length} 条链路与 ${cards.length} 张卡的显存水位。`;
    const refreshBtn=$('dgDiagRefresh');
    if(refreshBtn&&!error&&data)refreshBtn.title=`最近更新 ${dgClockText(Date.now())}${server.hostname?' · '+server.hostname:''}`;
    dgDiagBadgeFromMetrics(data);
    const speechBody=$('dgSpeechBody'),speechMeta=$('dgSpeechMeta');
    if(speechBody){
      const m=data?.meeting?.host||{},txt=m.last_text||'';
      speechMeta.textContent=(data?.meeting?.speaking)?'正在播报':'自动待命';
      speechBody.replaceChildren(dgEl('strong','',txt?'最近一次播报':'尚未播报'),dgEl('p','',txt||'发送播报或手动播放后，这里显示原文。'));
    }
  }
  function dgRenderProps(){
    const s=KunyuRehearsal.state||{},st=KunyuRehearsal.status?.()||{};
    const map={'舞台声音':!s.audio?.muted&&s.stage?.output_local_muted!==true,'字幕':!!s.captions?.visible&&s.captions?.mode!=='off','舞台大屏':!!s.display?.bigscreen,'录制':!!s.avatar?.recording};
    desk.querySelectorAll('[data-dg-output]').forEach(btn=>{
      const name=btn.dataset.dgOutput,real=document.querySelector(`.output-strip [data-output="${name}"]`);
      const on=!!map[name];
      btn.classList.toggle('is-on',on);
      btn.classList.toggle('is-rec',name==='录制'&&on);
      btn.setAttribute('aria-pressed',String(on));
      btn.disabled=real?real.disabled:!st.writable;
    });
    const mode=s.captions?.mode||'all';
    const unsafe=typeof rehearsalSafe==='function'&&rehearsalSafe();
    const capLabel=$('dgCaptionLabel');
    if(capLabel){capLabel.classList.toggle('is-on',!!s.captions?.visible&&mode!=='off');}
    const scope=$('dgSubScope');
    if(scope){
      scope.querySelectorAll('[data-dg-scope]').forEach(b=>{
        const on=b.dataset.dgScope===mode;
        b.classList.toggle('active',on);b.setAttribute('aria-pressed',String(on));
        b.disabled=!st.writable||unsafe;
      });
    }
  }
  function dgRenderLocalStatus(){
    if(dgView!=='diag')return;
    const s=KunyuRehearsal.state||{},st=KunyuRehearsal.status?.()||{};
    const online=!!s.stage?.online&&!s.stage?.stale;
    const connected=online&&s.stage?.connected!==false;
    const stageEl=$('dgKpiStage');if(stageEl)stageEl.textContent=connected?'在线':(online?'待确认':(s.stage?.online?'过期':'离线'));
    const stageSub=$('dgKpiStageSub');if(stageSub)stageSub.textContent=s.stage?.page?('页面 '+s.stage.page):'等待连接';
    const v=s.avatar?.video||{},presented=!!v.presented;
    const frameEl=$('dgKpiFrame');if(frameEl)frameEl.textContent=presented?'正常':(online?'等待帧':'未连接');
    const frameSub=$('dgKpiFrameSub');if(frameSub)frameSub.textContent=Number.isFinite(v.last_frame_age_ms)?('最近帧 '+dgAgeText(v.last_frame_age_ms)):(presented?'模拟输出':'等待回传');
    const revEl=$('dgKpiRev');if(revEl)revEl.textContent='v'+(s.revision??0);
    const ageEl=$('dgKpiAge');if(ageEl)ageEl.textContent=dgAgeText(Date.now()-(typeof frameAt!=='undefined'?frameAt:Date.now()));
    const modeNow=document.body.dataset.guide||'';
    const isLive=modeNow==='live'||!!s.meeting?.running;
    const list=playable(),liveCue=isLive?agendaBoard?.guideView?.()?.cue:null;
    const cur=liveCue?list.find(c=>c.id===liveCue.id)||liveCue:currentCue();
    const curIdx=cur?list.findIndex(c=>c===cur||c.id===cur.id):-1;
    const totalMin=list.reduce((n,c)=>n+(Number(c.minutes)||0),0);
    const agendaMeta=$('dgAgendaMeta');if(agendaMeta)agendaMeta.textContent=list.length?`${list.length} 环节 · ${totalMin} 分钟`:'暂无环节';
    const agenda=$('dgDiagAgenda');
    if(agenda){
      agenda.replaceChildren();
      if(!list.length)agenda.append(dgEl('li','diag-empty','当前没有可播环节。'));
      list.forEach((c,i)=>{
        const isCur=i===curIdx,isDone=isLive&&curIdx>0&&i<curIdx,isNext=curIdx>=0&&i===curIdx+1;
        const li=dgEl('li',isCur?'is-current':(isDone?'is-done':''));
        li.append(dgEl('span','idx',String(i+1).padStart(2,'0')),dgEl('span','name',title(c)));
        if(isCur){li.append(dgEl('em','',isLive?'进行中':'准备中'));}
        else if(isDone){li.append(dgEl('small','is-muted','已完成'));}
        else if(isNext){li.append(dgEl('small','is-next','下一项'));}
        else li.append(dgEl('small','',(Number(c.minutes)||0)+' 分钟'));
        agenda.append(li);
      });
    }
    const chips=$('dgOutChips'),outMeta=$('dgOutMeta'),outDesc=$('dgOutDesc');
    const safe=typeof rehearsalSafe==='function'?rehearsalSafe():false;
    const capOn=!!s.captions?.visible&&s.captions?.mode!=='off';
    if(outMeta)outMeta.textContent=safe?'安全画面 · 静音':(s.audio?.muted?'已静音':'正常播出');
    if(outDesc)outDesc.textContent=safe?'当前画面：安全垫片（已遮蔽观众大屏）':'当前画面：'+(cur?title(cur):(s.program?.scene||'—'));
    if(chips){
      chips.replaceChildren();
      const defs=[
        ['舞台声音',!s.audio?.muted,!!s.audio?.muted],
        ['字幕',capOn,false],
        ['舞台大屏',online,false],
        ['录制',!!s.avatar?.recording,false]
      ];
      defs.forEach(([label,on,warn])=>{
        const chip=dgEl('span','chip'+(on?'':' off')+(warn?' warn':''));
        chip.append(dgEl('i',''),document.createTextNode(label));chips.append(chip);
      });
    }
  }
  async function dgLoadMetrics(force){
    if(dgDiagBusy)return;
    dgDiagBusy=true;
    const btn=$('dgDiagRefresh');if(btn)btn.disabled=true;
    try{const data=await dgRead(force?'./api/admin/metrics?refresh=1':'./api/admin/metrics');dgRenderMetrics(data,false);}
    catch(_){dgRenderMetrics(null,true);}
    finally{dgDiagBusy=false;if(btn)btn.disabled=false;}
  }
  async function dgLoadMinutes(){
    const meta=$('dgMinutesMeta'),body=$('dgMinutesBody');if(!body)return;
    try{
      const data=await dgRead('./api/host/minutes/list');
      const items=Array.isArray(data?.items)?data.items:[];
      if(meta)meta.textContent=items.length?items.length+' 场':'暂无纪要';
      body.replaceChildren();
      const latest=items.find(i=>i.latest)||items[0];
      if(latest){
        body.append(dgEl('p','',(latest.time||'')+' · '+(latest.title||latest.meeting_id||'')+' · '+(latest.status||'已完成')));
        const open=dgEl('a','','打开最近纪要 ↗');open.href='/minutes.html?file='+encodeURIComponent(latest.file||'');open.target='_blank';open.rel='noopener';
        const all=dgEl('a','','纪要列表');all.href='/minutes.html';all.target='_blank';all.rel='noopener';all.style.marginLeft='12px';
        body.append(open,all);
      }else body.append(dgEl('p','','还没有会议纪要。'));
    }catch(err){if(meta)meta.textContent='不可用';body.replaceChildren(dgEl('p','','纪要不可用：'+(err?.message||err)));}
  }
  async function dgLoadMeeting(){
    const meta=$('dgMeetMeta'),body=$('dgMeetBody'),endBtn=$('dgMeetEnd');if(!body)return;
    try{
      const data=await dgRead('./api/host/status');
      const live=window.meetingIsLive?window.meetingIsLive(data):!!(data?.brain&&['discussing','closing'].includes(data.brain.state));
      if(meta)meta.textContent=live?'会议进行中':'未开会';
      const inst=data?.sessionid||'';
      body.textContent=live?('已进行 '+(data.mode||'会议')+(inst?' · '+inst:'')):'开始听会请到会议主持页，这里只做播出控制。';
      const writable=!!KunyuRehearsal.status?.().writable;
      if(endBtn)endBtn.hidden=!(live&&writable);
    }catch(err){if(meta)meta.textContent='状态不可用';body.textContent='会议状态读取失败：'+(err?.message||err);if(endBtn)endBtn.hidden=true;}
  }
  function dgInitDiagTools(){
    try{
      const ti=$('dgTokenInput'),ai=$('dgActorName');
      if(ti&&!ti.value)ti.value=localStorage.getItem('kunyu_control_token_v1')||'';
      if(ai&&!ai.value)ai.value=sessionStorage.getItem('kunyu_show_actor_v1')||'';
    }catch(_){}
    if(typeof window.loadBaseline==='function')window.loadBaseline($('dgBaseMeta'),$('dgBaseText'),$('dgBaseRestore'));
    else{const m=$('dgBaseMeta');if(m)m.textContent='不可用';}
  }
  function dgStartDiag(){
    dgRenderLocalStatus();
    dgLoadMetrics();dgDiagTimer=setInterval(()=>{if(!document.hidden)dgLoadMetrics();},5000);
    dgAgeTimer=setInterval(()=>{if(!document.hidden)dgRenderLocalStatus();},1000);
    dgLoadMinutes();dgMinutesTimer=setInterval(()=>{if(!document.hidden)dgLoadMinutes();},10000);
    dgLoadMeeting();dgMeetingTimer=setInterval(()=>{if(!document.hidden)dgLoadMeeting();},10000);
    dgInitDiagTools();
  }
  let dgLogsSig='';
  function dgRenderLogs(){
    const rows=$('dgLogRows'),foot=$('dgLogFoot'),meta=$('dgLogsMeta');
    if(!rows)return;
    const first=dgLogsItems[0],last=dgLogsItems[dgLogsItems.length-1];
    const sig=[dgLogsError,dgLogsFilter,dgLogsQuery,dgLogsItems.length,first?.at||first?.ts||first?.ts_ms||'',first?.action||'',first?.status||'',last?.at||last?.ts||last?.ts_ms||''].join('|');
    if(sig===dgLogsSig&&rows.childNodes.length)return;
    dgLogsSig=sig;
    rows.replaceChildren();
    const q=dgLogsQuery.trim().toLowerCase();
    const all=dgLogsItems.map(row=>{
      const bad=/error|deny|fail/.test(String(row.status||''));
      const degraded=!bad&&(row.degraded===true||String(row.degraded||'').toLowerCase()==='true'||/degrad/.test(String(row.status||'')));
      const action=String(row.action||'');
      const label=DG_ACTION_LABELS[action]||action||'其他操作';
      const when=row.at||row.ts||row.time||row.ts_ms;
      const time=dgClockText(when);
      const actor=row.actor||'—';
      const msg=bad?(row.message||'失败'):degraded?(row.message||'未确认（降级）'):'已完成';
      const hb=action==='lease_renew';
      return {raw:row,time,actor,label,msg,bad,degraded,hb,tone:bad?'bad':degraded?'warn':'ok',cat:bad||degraded?'err':'ctrl'};
    });
    const heartbeats=all.filter(r=>r.hb).length;
    let list=all;
    if(dgLogsFilter==='err')list=list.filter(r=>r.bad);
    else if(dgLogsFilter==='warn')list=list.filter(r=>r.degraded);
    else if(dgLogsFilter==='ctrl')list=list.filter(r=>!r.hb&&r.cat==='ctrl');
    const visible=list.filter(r=>!r.hb);
    const shown=(dgLogsFilter==='err'||dgLogsFilter==='warn')?list:visible;
    const filtered=q?shown.filter(r=>[r.time,r.label,r.actor,r.msg,r.bad?'告警':r.degraded?'降级':'播控'].join(' ').toLowerCase().includes(q)):shown;
    if(dgLogsError){
      rows.append(dgEl('div','log-empty','审计暂不可用：'+dgLogsError));
    }else if(!filtered.length){
      rows.append(dgEl('div','log-empty',q?'没有匹配的事件。':dgLogsFilter==='err'?'当前没有告警事件。':'还没有播控操作。'));
    }else{
      filtered.forEach(r=>{
        const row=dgEl('div','log-row');
        row.dataset.tone=r.tone;
        row.append(dgEl('span','log-time tabular',r.time));
        const tagWrap=dgEl('span','');
        const tagCls=r.bad?' is-hist-red':r.degraded?' is-warn':'';
        const tagTxt=r.bad?'告警':r.degraded?'降级':'播控';
        tagWrap.append(dgEl('span','log-tag'+tagCls,tagTxt));
        const actorEl=dgEl('span','log-actor',dgShortActor(r.actor));if(r.actor)actorEl.title=r.actor;row.append(tagWrap,actorEl,dgEl('span','log-msg',r.label+' · '+r.msg));
        rows.append(row);
      });
    }
    if(foot)foot.textContent=`显示 ${filtered.length} 条${heartbeats?' · 已折叠 '+heartbeats+' 条续约心跳':''}`;
    if(meta)meta.textContent=dgLogsError?('读取失败'):(`${all.length-heartbeats} 条操作${heartbeats?' · '+heartbeats+' 条心跳已折叠':''}`);
    const b=$('dgNavLogBadge');
    if(b){const n=all.length-heartbeats;b.hidden=!n;b.textContent=n?String(n):'';b.classList.remove('is-alert','is-solid-red');}
  }
  async function dgLoadAudit(){
    if(dgLogsBusy)return;
    dgLogsBusy=true;
    try{const data=await dgRead('./api/show/audit?limit=50&exclude=lease_renew');dgLogsItems=Array.isArray(data?.items)?data.items:[];dgLogsError='';}
    catch(err){dgLogsError=err?.message||String(err);}
    finally{dgLogsBusy=false;}
    dgRenderLogs();
  }
  function dgStartLogs(){dgLoadAudit();dgLogsTimer=setInterval(()=>{if(!document.hidden)dgLoadAudit();},5000);}
  function dgPfBadge(status){
    const b=$('dgNavPfBadge');if(!b)return;
    const go=status==='GO',noGo=status==='NO-GO';
    b.hidden=false;b.textContent=go?'GO':noGo?'NO-GO':(status?'!':'—');
    b.classList.toggle('is-alert',!go&&!noGo);
    b.classList.toggle('is-solid-red',noGo);
  }
  function dgPfActionNode(action,retry){
    if(!action)return null;
    if(action.kind==='open'&&action.href){
      const a=dgEl('a','btn btn-outline btn-sm',(action.label||'打开')+' ↗');
      a.href=action.href;a.target='_blank';a.rel='noopener';return a;
    }
    if(action.kind==='retry'){
      const b=dgEl('button','btn btn-outline btn-sm',action.label||'重新预检');b.type='button';
      b.addEventListener('click',retry);return b;
    }
    return null;
  }
  function dgRenderPreflight(data,checks,error){
    dgPfData=data||null;dgPfChecks=checks||[];
    const list=$('dgPfList'),heading=$('dgPfHeading'),desc=$('dgPfDesc'),pctEl=$('dgPfPct'),ring=$('dgPfRing');
    const status=data?.status||'';
    const total=dgPfChecks.length,pass=dgPfChecks.filter(c=>c.ok).length,pct=total?Math.round(pass*100/total):0;
    const criticalFail=dgPfChecks.filter(c=>!c.ok&&c.critical);
    if(ring){
      ring.style.strokeDashoffset=(163.36*(1-pct/100)).toFixed(2);
      ring.classList.toggle('is-go',status==='GO');
    }
    if(pctEl)pctEl.textContent=total?pct+'%':'—';
    const liveNow=!!(document.body.dataset.guide==='live'||KunyuRehearsal?.state?.meeting?.running);
    if(heading)heading.textContent=error?'预检未确认':total?(status==='GO'?(liveNow?'会议中巡检 · 全部正常':'可以上线'):(liveNow?'会议中巡检 · 存在未就绪项':'存在阻塞项，暂不可以上线')):'等待预检';
    if(desc)desc.textContent=error?error:total?(`${pass}/${total} 项通过`+(criticalFail.length?' · 必需项未过：'+criticalFail.map(c=>c.label||c.id).join('、'):'')):'预检服务未返回检查项。';
    if(list){
      list.replaceChildren();
      if(error){
        const row=dgEl('div','check-row');row.append(dgEl('span','check-mark warn','!'),dgEl('div','check-copy',error));list.append(row);
      }else if(!total){
        const row=dgEl('div','check-row');row.append(dgEl('span','check-mark warn','!'),dgEl('div','check-copy','预检服务未返回检查项。'));list.append(row);
      }else{
        dgPfChecks.forEach(check=>{
          const ok=!!check.ok;
          const neutral=check.id==='kb'&&!ok&&!check.critical;
          const mark=dgEl('span','check-mark '+(ok?'pass':check.critical?'fail':'warn'),ok?'✓':check.critical?'✕':'!');
          const copy=dgEl('div','check-copy');
          copy.append(dgEl('div','check-title',(check.label||check.id||'检查')+(check.critical?'（必需）':'')));
          if(check.detail)copy.append(dgEl('div','check-desc',check.detail));
          const act=dgPfActionNode(check.action,()=>dgLoadPreflight(true));
          if(act&&!ok){const acts=dgEl('div','check-actions');acts.append(act);copy.append(acts);}
          const tag=dgEl('span','check-tag'+(check.critical&&!ok?' fail':''),check.critical?'必需':(neutral?'待确认':'可选'));
          const row=dgEl('div','check-row');row.dataset.check=check.id||'';row.dataset.tone=ok?'ok':criticalFail.includes(check)?'fail':'warn';
          row.append(mark,copy,tag);list.append(row);
        });
      }
    }
    dgPfBadge(error?'':status);
  }
  function dgPfMarkRefreshing(){
    dgPfData=null;dgPfChecks=[];
    const heading=$('dgPfHeading'),desc=$('dgPfDesc'),pctEl=$('dgPfPct'),ring=$('dgPfRing'),list=$('dgPfList');
    if(ring){ring.style.strokeDashoffset='163.36';ring.classList.remove('is-go');}
    if(pctEl)pctEl.textContent='—';
    if(heading)heading.textContent='预检核验中…';
    if(desc)desc.textContent='已切回页面，正在重新读取预检结果…';
    if(list){
      list.replaceChildren();
      const row=dgEl('div','check-row');
      row.append(dgEl('span','check-mark warn','!'),dgEl('div','check-copy','正在核验预检结果…'));
      list.append(row);
    }
    dgPfBadge('');
  }
  async function dgLoadPreflight(manual=false,force=false){
    if(dgPfBusy&&!force)return;
    const seq=++dgPfSeq;
    dgPfBusy=true;
    const btns=[$('dgPfRefresh'),$('dgPfRetryAll')].filter(Boolean);
    if(manual)btns.forEach(b=>{b.disabled=true;});
    const started=Date.now();
    try{
      const data=typeof window.deskPreflight==='function'?await window.deskPreflight():await dgRead('./api/show/preflight');
      if(seq!==dgPfSeq)return;
      const checks=Array.isArray(data?.checks)?data.checks:[];
      dgRenderPreflight(data,checks,'');
      if(manual&&typeof note==='function')note('预检已刷新 · 舞台 '+(data?.status||'—')+' · '+(Date.now()-started)+'ms','stage');
    }catch(err){
      if(seq!==dgPfSeq)return;
      dgRenderPreflight(null,[],'预检不可用：'+(err?.message||err));
    }finally{
      btns.forEach(b=>{b.disabled=false;});
      if(seq===dgPfSeq)dgPfBusy=false;
    }
  }
  function dgStartPf(){dgLoadPreflight();dgPfTimer=setInterval(()=>{if(!document.hidden)dgLoadPreflight();},10000);}
  function dgStopTimers(){
    clearInterval(dgDiagTimer);dgDiagTimer=0;
    clearInterval(dgAgeTimer);dgAgeTimer=0;
    clearInterval(dgMinutesTimer);dgMinutesTimer=0;
    clearInterval(dgMeetingTimer);dgMeetingTimer=0;
    clearInterval(dgLogsTimer);dgLogsTimer=0;
    clearInterval(dgPfTimer);dgPfTimer=0;
  }
  let dgDocsMoved=false,dgDocsFoldHome=null,dgDocsEditorHome=null;
  function dgPutBack(el,home){
    if(!el||!home||!home.parent)return;
    if(home.next&&home.next.parentNode===home.parent)home.parent.insertBefore(el,home.next);
    else home.parent.appendChild(el);
  }
  function dgMountDocs(){
    const mount=$('dgDocsMount'),fold=$('rundownFold'),editor=$('editorHome');
    if(!mount)return;
    if(!dgDocsMoved&&fold&&editor){
      dgDocsFoldHome={parent:fold.parentNode,next:fold.nextSibling};
      dgDocsEditorHome={parent:editor.parentNode,next:editor.nextSibling};
      dgDocsMoved=true;
    }
    if(fold&&fold.parentNode!==mount)mount.append(fold);
    if(editor&&editor.parentNode!==mount)mount.append(editor);
    const matTab=document.querySelector('[data-tab="materials"]');
    if(matTab)matTab.click();
    if(fold&&fold.tagName==='DETAILS')fold.open=true;
  }
  function dgRestoreDocs(){
    if(!dgDocsMoved)return;
    dgDocsMoved=false;
    $('editorHome')?.querySelectorAll(':scope > .deck-card').forEach(n=>n.remove());
    dgPutBack($('rundownFold'),dgDocsFoldHome);
    dgPutBack($('editorHome'),dgDocsEditorHome);
    // 资料视图借用议程 tab 的列表/编辑器容器，离开时必须切回议程并重建运行单；
    // 否则 agendaBoard 已被 list() 销毁，直播状态会退化成“核对当前环节”。
    const agendaTab=document.querySelector('[data-tab="agenda"]');
    if(agendaTab&&(!agendaBoard||tab!=='agenda'))agendaTab.click();
  }
  function dgSetView(view){
    view=['stage','docs','diag','logs','preflight'].includes(view)?view:'stage';
    if(view!=='stage')dgCloseDocsDrawer();
    if(view!=='docs')dgRestoreDocs();
    dgStopTimers();
    dgView=view;
    desk.dataset.view=view;
    desk.classList.toggle('is-page',view!=='stage');
    show('dgDocsView',view==='docs');
    show('dgDiagView',view==='diag');
    show('dgLogsView',view==='logs');
    show('dgPreflightView',view==='preflight');
    desk.querySelectorAll('[data-dg-nav]').forEach(btn=>{
      const on=btn.dataset.dgNav===view;
      btn.classList.toggle('is-active',on);
      if(on)btn.setAttribute('aria-current','page');else btn.removeAttribute('aria-current');
    });
    if(view==='docs')dgMountDocs();
    else if(view==='diag')dgStartDiag();
    else if(view==='logs')dgStartLogs();
    else if(view==='preflight')dgStartPf();
    if(view!=='stage')window.scrollTo({top:0});
  }
  function dgInitDiagEvents(){
    const scope=$('dgDiagView');
    if(scope){
      $('dgDiagRefresh')?.addEventListener('click',()=>dgLoadMetrics(true));
      $('dgTokenSave')?.addEventListener('click',()=>{
        try{localStorage.setItem('kunyu_control_token_v1',($('dgTokenInput')?.value||'').trim())}catch(_){}
        try{sessionStorage.setItem('kunyu_show_actor_v1',($('dgActorName')?.value||'').trim())}catch(_){}
        location.reload();
      });
      $('dgBaseRestore')?.addEventListener('click',()=>{
        if(typeof window.restoreBaseline==='function')window.restoreBaseline($('dgBaseMeta'),$('dgBaseText'),$('dgBaseRestore'));
        else if(typeof note==='function')note('调音功能不可用','error');
      });
      $('dgMeetBack')?.addEventListener('click',()=>{dgSetView('stage');$('guideTitle')?.focus?.({preventScroll:true});});
      $('dgMeetEnd')?.addEventListener('click',event=>{
        if(typeof window.endMeetingAndStage==='function')window.endMeetingAndStage(event.currentTarget);
        else if(typeof note==='function')note('结束会议不可用','error');
      });
    }
    const seg=$('dgLogSeg');
    if(seg)seg.addEventListener('click',event=>{
      const btn=event.target.closest?.('[data-dg-log-filter]');if(!btn)return;
      dgLogsFilter=btn.dataset.dgLogFilter||'all';
      seg.querySelectorAll('[data-dg-log-filter]').forEach(b=>b.classList.toggle('active',b===btn));
      dgRenderLogs();
    });
    $('dgLogSearch')?.addEventListener('input',event=>{dgLogsQuery=event.target.value||'';dgRenderLogs();});
    $('dgPfRefresh')?.addEventListener('click',()=>dgLoadPreflight(true));
    $('dgPfRetryAll')?.addEventListener('click',()=>dgLoadPreflight(true));
    $('dgPfCopy')?.addEventListener('click',async()=>{
      const status=dgPfData?.status||'',checks=dgPfChecks;
      const text=typeof window.preflightMarkdown==='function'?window.preflightMarkdown(status,checks):
        ['## 上线预检 · 舞台 '+(status||'未知'),...checks.map(c=>'- ['+(c.ok?'x':' ')+'] '+(c.label||c.id)+' · '+(c.ok?'PASS':'FAIL')+' — '+(c.detail||''))].join('\n');
      if(typeof window.copyDiagnosis==='function')window.copyDiagnosis(text);
      else{try{await navigator.clipboard.writeText(text);if(typeof note==='function')note('诊断清单已复制','stage');}catch(_){if(typeof note==='function')note('复制失败','error');}}
    });
  }
  /* v6 纸面演播室：侧栏、顶栏主题与时钟（只挂已有动作，不改播控语义）。 */
  const setSidebarCollapsed=collapsed=>{
    const shell=$('dgShell');if(!shell)return;
    shell.classList.toggle('is-sb-collapsed',collapsed);
    $('dgSidebarToggle')?.setAttribute('aria-label',collapsed?'展开侧栏':'收起侧栏');
    if($('dgSidebarToggle'))$('dgSidebarToggle').title=collapsed?'展开侧栏':'收起侧栏';
  };
  $('dgSidebarToggle')?.addEventListener('click',()=>setSidebarCollapsed(true));
  $('dgExpandSb')?.addEventListener('click',()=>setSidebarCollapsed(false));
  /* 低频运维组：桌面折叠，窄屏横向条保持可直达。 */
  const opsGroup=$('dgSbOps'),opsMq=window.matchMedia?.('(max-width:899px)');
  const syncOpsOpen=()=>{if(opsGroup&&opsMq)opsGroup.open=!!opsMq.matches;};
  syncOpsOpen();opsMq?.addEventListener?.('change',syncOpsOpen);
  $('dgThemeBtn')?.addEventListener('click',()=>window.KunyuTheme?.toggle?.());
  desk.querySelectorAll('[data-dg-nav]').forEach(btn=>{
    btn.addEventListener('click',()=>{
      if(btn.disabled)return;
      const nav=btn.dataset.dgNav;
      if(nav==='stage')dgSetView('stage');
      else if(nav==='docs'||nav==='diag'||nav==='logs'||nav==='preflight')dgSetView(nav);
    });
  });
  desk.querySelectorAll('[data-dg-output]').forEach(btn=>{
    btn.addEventListener('click',()=>{
      if(btn.disabled)return;
      const real=document.querySelector(`.output-strip [data-output="${btn.dataset.dgOutput}"]`);
      if(real&&!real.disabled)real.click();
    });
  });
  $('dgSubScope')?.addEventListener('click',event=>{
    const b=event.target.closest?.('[data-dg-scope]');if(!b||b.disabled)return;
    const value=b.dataset.dgScope,visible=value!=='off';
    const label={all:'全部',host_only:'仅主持',off:'关闭'}[value]||value;
    if(typeof window.rehearsalWrite==='function')window.rehearsalWrite('captions_set',{visible,mode:value},'字幕范围：'+label);
    else if(typeof note==='function')note('播控通道尚未就绪','error');
  });
  dgInitDiagEvents();
  const paintClock=()=>{const n=$('dgClock');if(!n)return;const d=new Date();
    n.textContent=[d.getHours(),d.getMinutes(),d.getSeconds()].map(v=>String(v).padStart(2,'0')).join(':');};
  paintClock();setInterval(()=>{if(!document.hidden)paintClock();},1000);
  $('guidePosition').onclick=openAgendaDialog;
  $('guideMore').onclick=()=>{
    const d=$('guideDetails');if(!d)return;
    d.open=!d.open;
    $('guideMore').setAttribute('aria-expanded',String(d.open));
    if(d.open)d.scrollIntoView({block:'nearest'});
  };
  $('guideDetails').addEventListener('toggle',()=>{
    $('guideMore')?.setAttribute('aria-expanded',String($('guideDetails').open));
  });
  $('guideAgendaClose').onclick=closeAgendaDialog;
  $('guideSpeechRetry').onclick=()=>{if(!$('guideSpeechRetry').disabled)void retryCurrentSpeech();};
  $('guideSpeechContinue').onclick=()=>{if(!$('guideSpeechContinue').disabled)void continueDespiteSpeechIssue();};
  $('guideSpeechDiag').onclick=()=>{if(!$('guideSpeechDiag').disabled)dgSetView('diag');};
  agendaDialog?.addEventListener('cancel',event=>{event.preventDefault();closeAgendaDialog();});
  agendaDialog?.addEventListener('close',()=>{$('guidePosition')?.setAttribute('aria-expanded','false');});
  $('guideAgendaList').addEventListener('click',event=>{
    const row=event.target.closest?.('button[data-guide-agenda-cue]');
    if(!row||row.disabled)return;
    const id=row.dataset.guideAgendaCue,mode=document.body.dataset.guide;
    closeAgendaDialog();
    if((mode==='local'||mode==='ready')&&id)previewCue(id);
  });
  $('guideScript').addEventListener('scroll',paintScriptFade,{passive:true});
  timingTimer=setInterval(()=>{if(!document.hidden)paintTiming();},1000);
  window.addEventListener('resize',()=>{sync();paintScriptFade();});
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){window.KunyuDirectorMirror?.deactivate?.();return;}
    sync();
    if(dgView==='preflight'){
      dgPfMarkRefreshing();
      dgLoadPreflight(false,true);
    }
  });
  window.addEventListener('pagehide',()=>{clearInterval(timingTimer);timingTimer=0;window.KunyuDirectorMirror?.deactivate?.();});
  window.KunyuDirectorGuide={sync,mayConnect:(frame,s)=>
    !full&&frame===mounted&&!deviceIssue(s)&&['live','ready'].includes(document.body.dataset.guide)};
  sync();
  setTimeout(()=>{if(!bootGateDone){bootGateDone=true;sync();}},3600);
  setTimeout(()=>{if(document.hidden||dgView!=='stage')return;dgLoadMetrics(false);dgLoadPreflight(false);},1800);
})();
