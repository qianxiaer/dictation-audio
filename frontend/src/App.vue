<template>
<div class="wrap" :class="{'has-playbar': !!playBar}">
  <div v-if="loadingText" class="loading-overlay" role="alert" aria-live="polite">
    <div class="loading-box">
      <div class="spinner"></div>
      <p class="loading-text">{{ loadingText }}</p>
      <p class="loading-sub">请稍等，不要刷新页面，也不要连点</p>
    </div>
  </div>
  <div v-if="!user && !setupChecked" class="login card">
    <div class="brand-mark" aria-hidden="true">听</div>
    <h1>词语听写</h1><p class="muted">正在打开，请稍等…</p>
  </div>
  <!-- 首次设置（users 为空时） -->
  <div v-else-if="!user && needSetup" class="login card">
    <div class="brand-mark" aria-hidden="true">听</div>
    <h1>词语听写</h1><p class="muted">首次使用，先创建管理员账号</p>
    <input v-model="setupForm.username" placeholder="管理员用户名" autocomplete="username" aria-label="管理员用户名">
    <input v-model="setupForm.password" type="password" placeholder="密码（至少 8 位）" autocomplete="new-password" aria-label="管理员密码，至少 8 位">
    <input v-model="setupForm.password2" type="password" placeholder="确认密码" autocomplete="new-password" aria-label="确认管理员密码"
      @keyup.enter="doSetup">
    <input v-if="setupTokenRequired" v-model="setupForm.setup_token" placeholder="首次设置令牌（部署时设置的 SETUP_TOKEN）"
      autocomplete="off" aria-label="首次设置令牌" @keyup.enter="doSetup">
    <button class="primary big" @click="doSetup" :disabled="busy">创建管理员并进入</button>
    <p class="muted">创建后用这个账号登录，再到「管理」页填写 MiniMax 密钥、创建老师账号。</p>
    <p v-if="err" class="err">{{ err }}</p>
  </div>

  <!-- 登录 -->
  <div v-else-if="!user" class="login card">
    <div class="brand-mark" aria-hidden="true">听</div>
    <h1>词语听写</h1><p class="muted">拍照识别词语，生成听写音频发给家长</p>
    <input v-model="loginForm.username" placeholder="账号" autocomplete="username" aria-label="账号">
    <input v-model="loginForm.password" type="password" placeholder="密码" autocomplete="current-password" aria-label="密码" @keyup.enter="login">
    <button class="primary big" @click="login" :disabled="pending.login">{{ pending.login ? '登录中…' : '登录' }}</button>
    <p v-if="err" class="err">{{ err }}</p>
  </div>

  <template v-else>
    <!-- 顶部导航固定吸顶；任务详情页自带吸顶头部（返回+标题+步骤条），不再叠加全局导航 -->
    <header v-if="view!=='task'" class="topnav">
      <b>词语听写</b><span class="muted topnav-name">{{ user.display_name || user.username }}</span>
      <span class="sp"></span>
      <button v-if="user.role!=='admin'" :class="{on:view==='home'}"
        :aria-current="view==='home' ? 'page' : undefined"
        @click="goNav('home')">首页</button>
      <button v-if="user.role!=='admin'" :class="{on:view==='wordbook'}"
        :aria-current="view==='wordbook' ? 'page' : undefined"
        @click="goNav('wordbook')">词语库</button>
      <button v-if="user.role==='admin'" :class="{on:view==='admin'}"
        :aria-current="view==='admin' ? 'page' : undefined"
        @click="goNav('admin')">管理</button>
      <button @click="showTheme=true">主题</button>
      <button @click="openPw">改密码</button>
      <button @click="logout" :disabled="pending.logout">退出</button>
    </header>
    <!-- 自助改密码（老师/管理员都可用） -->
    <div v-if="showPw" class="sheet-mask" @click.self="closePw">
      <div class="sheet" role="dialog" aria-label="修改密码">
        <div class="sheet-head"><b>修改密码</b>
          <div class="muted">改完后其他设备需用新密码重新登录，本机不用</div>
        </div>
        <input v-model="pwForm.old" type="password" placeholder="当前密码" aria-label="当前密码"
          autocomplete="current-password">
        <input v-model="pwForm.new" type="password" placeholder="新密码（至少 6 位）" aria-label="新密码，至少 6 位"
          autocomplete="new-password">
        <input v-model="pwForm.new2" type="password" placeholder="再输入一次新密码" aria-label="再输入一次新密码"
          autocomplete="new-password" @keyup.enter="changePassword">
        <p v-if="pwErr" class="err">{{ pwErr }}</p>
        <button class="primary sheet-btn" @click="changePassword"
          :disabled="pending.changePw">{{ pending.changePw ? '修改中…' : '确认修改' }}</button>
        <button class="sheet-btn sheet-cancel" @click="closePw"
          :disabled="pending.changePw">取消</button>
      </div>
    </div>
    <!-- 主题：外观模式 + 主题色（老师/管理员都可用，存本机） -->
    <div v-if="showTheme" class="sheet-mask" @click.self="showTheme=false">
      <div class="sheet" role="dialog" aria-label="主题设置">
        <div class="sheet-head"><b>主题</b>
          <div class="muted">外观和主题色只保存在这台手机上，刷新不丢失</div>
        </div>
        <p class="theme-label">外观</p>
        <div class="segmented theme-seg" role="group" aria-label="外观模式">
          <button v-for="m in themeModes" :key="m.id" :class="{on:themeMode===m.id}"
            :aria-pressed="themeMode===m.id"
            @click="setThemeMode(m.id)">{{ m.name }}</button>
        </div>
        <p class="theme-label">主题色</p>
        <div class="theme-accents">
          <button v-for="a in accents" :key="a.id" class="theme-row"
            :aria-pressed="accent===a.id" @click="setAccent(a.id)">
            <span class="accent-dot" :style="{background:a.color}"></span>
            <span>{{ a.name }}</span><span class="sp"></span>
            <span v-if="accent===a.id" class="theme-check" aria-hidden="true">✓</span>
          </button>
        </div>
        <button class="sheet-btn sheet-cancel" @click="showTheme=false">完成</button>
      </div>
    </div>
    <!-- 提示横幅避让吸顶栏（审查修复第5轮）：以前贴顶盖住返回/删除/
         导航按钮；现在按页面落在吸顶栏下方，成功提示不挡点击 -->
    <p v-if="msg" class="msg toast" :class="'toast-' + view" role="status">{{ msg }}</p>
    <p v-if="err" class="err toast-err" :class="'toast-' + view" role="alert" @click="err=''">{{ err }}<span class="muted">（点一下关闭）</span></p>
    <p v-if="playFallback" class="alert play-sheet">声音没自动播出来（手机浏览器限制），
      <button class="primary" @click="playFallbackNow">点这里播放{{ playFallback.label ? '：' + playFallback.label : '' }}</button>
      <button @click="playFallback=null">不用了</button></p>
    <!-- 整段播放底部播放条：只用于首页长按；第5步已有播放卡，不再叠加底部条 -->
    <div v-if="playBar" class="playbar" :class="{'above-stepbar': view==='task'}"
      role="region" aria-label="整段音频播放控制">
      <div class="playbar-row">
        <button class="primary playbar-toggle" @click="toggleBarPlay"
          :aria-label="playBar.playing ? '暂停' : '继续播放'">
          {{ playBar.playing ? '❚❚ 暂停' : '▶ 播放' }}</button>
        <div class="playbar-main">
          <div class="playbar-title">{{ playBar.title }}</div>
          <div class="playbar-time">{{ fmtTime(playBar.time) }} / {{ fmtTime(playBar.duration) }}</div>
        </div>
        <button class="playbar-stop" @click="stopBar" aria-label="停止播放并关闭播放条">■ 停止</button>
      </div>
      <input class="seek playbar-seek" type="range" min="0" step="0.1"
        :max="playBar.duration || 0" :value="playBar.time"
        :disabled="!playBar.duration" aria-label="播放进度，可拖动"
        @input="onBarSeekInput" @change="onBarSeekChange">
    </div>

    <!-- 历史/首页 -->
    <section v-if="view==='home' && user.role!=='admin'">
      <h2 class="large-title">听写</h2>
      <div class="row home-tools"><input v-model="search" placeholder="搜索课文名" aria-label="搜索课文名" @input="onSearch"></div>
      <button class="primary new-task-btn" @click="newTask" :disabled="pending.newTask || openingTaskId">{{ pending.newTask ? '创建中…' : '+ 新建听写' }}</button>
      <p class="muted" v-if="usage">今日已用：语音合成 {{ usage.today.tts?.chars||0 }} 字 ·
        照片识别 {{ usage.today.vision?.calls||0 }} 次<span v-if="usage.limits.daily_chars">
        （日上限 {{ usage.limits.daily_chars }} 字）</span></p>
      <p v-if="tasks.length" class="muted">点开听写；长按一条可改名、复制、分享或删除。</p>
      <div class="grouped">
      <div v-for="t in tasks" :key="t.id" class="card row task-card"
        :class="{opening: openingTaskId===t.id, 'open-blocked': openingTaskId && openingTaskId!==t.id}"
        :aria-busy="openingTaskId===t.id ? 'true' : undefined"
        @click="lpClick(t)" @contextmenu.prevent
        @pointerdown="lpStart(t,$event)" @pointermove="lpMove($event)"
        @pointerup="lpEnd" @pointercancel="lpEnd" @pointerleave="lpEnd">
        <div class="task-title"><b>{{ t.title }}</b><div class="muted"><span>{{ t.word_count }} 词</span><span class="badge" :class="taskBadgeClass(t)">{{ taskStatusText(t) }}</span>
          <span v-if="!t.mine">· {{ t.owner_name }} 分享</span></div></div>
        <span class="sp"></span><span class="muted">{{ (t.updated_at||'').slice(0,10) }}</span>
        <span v-if="openingTaskId===t.id" class="muted" role="status">打开中…</span>
        <span v-else class="muted chevron" aria-hidden="true">›</span>
      </div>
      </div>
      <button v-if="tasksHasMore" class="sheet-btn"
        :disabled="pending.loadMore" @click="loadMoreTasks">
        {{ pending.loadMore ? '加载中…' : '加载更早的听写' }}</button>
      <p v-if="tasks.length>=200" class="muted">已显示 {{ tasks.length }} 条，更早的听写也可以用上面搜索框找。</p>
      <p v-if="!tasksLoaded && !tasks.length" class="empty">正在读取听写…</p>
      <p v-else-if="tasksLoaded && !tasks.length" class="empty">{{ search ? '没有找到「' + search + '」相关的听写。' : '还没有听写，点「新建听写」开始。' }}</p>
    </section>

    <!-- 长按功能框（底部操作菜单） -->
    <div v-if="sheetTask && view==='home'" class="sheet-mask" @click.self="closeSheet">
      <div class="sheet" role="dialog" aria-label="听写操作">
        <div class="sheet-head"><b>{{ sheetTask.title }}</b>
          <div class="muted">{{ sheetTask.word_count }} 词 ·
            {{ taskStatusText(sheetDetail || sheetTask) }} ·
            {{ (sheetTask.updated_at||'').slice(0,10) }}
            <span v-if="!sheetTask.mine">· {{ sheetTask.owner_name }} 分享（只读）</span></div>
        </div>
        <p v-if="!sheetDetail && !sheetLoadErr" class="muted">正在读取播放、下载和分享信息…</p>
        <p v-else-if="!sheetDetail && sheetLoadErr" class="err">播放和分享信息没读出来，关掉重开试试；改名、复制、删除仍可用。</p>
        <p v-if="sheetDetail?.exports?.some(e=>!e.missing) && sheetDetail.status!=='exported'"
          class="alert">下面是上次拼接的音频，词语或设置已改动，可能和当前清单对不上；
          要最新版请打开听写到第 5 步重新拼接。</p>
        <p v-else-if="sheetDetail?.exports?.length && sheetDetail.exports.every(e=>e.missing)"
          class="alert">{{ sheetDetail.exports.some(e=>e.corrupt)
            ? '拼接的音频文件已损坏，打开听写到第 5 步重新拼接后才能播放下载。'
            : '拼接的音频文件已过期清理，打开听写到第 5 步重新拼接后才能播放下载。' }}</p>
        <p v-if="isWeChat && sheetDetail?.exports?.some(e=>!e.missing)" class="alert">
          你正在微信里打开：点「下载 MP3」可能没反应。请点右上角「…」选择
          「在浏览器打开」后再下载，或长按「下载 MP3」转发给自己或家长。</p>
        <template v-if="sheetDetail?.exports?.some(e=>!e.missing)">
          <div v-for="e in sheetDetail.exports.filter(e=>!e.missing)" :key="e.id" class="row sheet-row">
            <button v-if="nowPlaying && nowPlaying.exportId===e.id" class="sheet-btn danger"
              @click="stopNowPlaying()">■ 停止播放{{ sheetDetail.exports.length>1 ? '第'+e.segment_no+'段' : '' }}</button>
            <button v-else class="sheet-btn" @click="sheetPlay(e)" :disabled="sheetBusy || pending.sheetPatch">▶ 播放{{ sheetDetail.exports.length>1 ? '第'+e.segment_no+'段' : '音频' }}</button>
            <a class="sheet-btn sheet-link" :href="exportUrl(e)" :download="e.display_name">下载 MP3{{ sheetDetail.exports.length>1 ? '（第'+e.segment_no+'段）' : '' }}</a>
          </div>
        </template>
        <button v-if="sheetTask.mine" class="sheet-btn" @click="renameTask(sheetTask)"
          :disabled="sheetBusy || pending.sheetPatch">
          {{ pending['rename'+sheetTask.id] ? '保存中…' : '改名' }}</button>
        <button class="sheet-btn" @click="sheetCopy" :disabled="sheetBusy || pending.sheetPatch">
          {{ pending.sheetCopy ? '复制中…' : '复制一份' }}</button>
        <div v-if="sheetTask.mine && sheetDetail" class="sheet-share">
          <div class="row wrap"><span>分享范围</span>
            <select v-model="sheetDetail.visibility" :disabled="sheetBusy" @change="sheetPatch({visibility:sheetDetail.visibility})">
              <option value="private">仅自己</option><option value="specified">指定老师</option>
              <option value="all">全部老师</option></select>
            <template v-if="sheetDetail.visibility==='specified'">
              <label v-for="t in teachers.filter(t=>t.id!==user.id)" :key="t.id" class="share-label">
                <input type="checkbox" :checked="sheetDetail.shared_with.includes(t.id)" :disabled="sheetBusy"
                  @change="sheetToggleShare(t.id,$event.target.checked)">{{ t.display_name||t.username }}</label>
            </template>
          </div>
          <p v-if="sheetDetail.visibility==='specified' && teachersReady
              && !teachers.some(t=>t.id!==user.id)" class="err">
            还没有其他老师账号，指定不了人；先选「仅自己」或「全部老师」。</p>
          <p class="muted">分享后对方只能查看和复制，不能修改你的原件。</p>
        </div>
        <button v-if="sheetTask.mine" class="sheet-btn danger" @click="sheetDelete"
          :disabled="sheetBusy || pending.sheetPatch">{{ pending.sheetDelete ? '删除中…' : '删除' }}</button>
        <button class="sheet-btn sheet-cancel" @click="closeSheet">取消</button>
      </div>
    </div>

    <!-- 任务编辑 -->
    <section v-if="view==='task' && task && user.role!=='admin'" class="taskpage">
      <!-- 吸顶头部：下滑时返回+标题+步骤条始终可见；复制不常用，放吸顶区下方 -->
      <div class="task-head">
        <div class="row taskbar"><button @click="finishTask">← 返回</button>
          <input v-model="task.title" @input="_titleDirty=true"
            @change="trackEdit(patchTask({title:task.title}))" class="title"
            placeholder="听写标题" aria-label="听写标题" :disabled="!task.mine">
          <button v-if="task.mine" class="danger" @click="delTask" :disabled="pending.delTask || pending.copyTask || busy">删除</button></div>
        <ol class="steps">
          <li v-for="(name,i) in stepNames" :key="name"
            :class="{cur: step===i+1, done: stepDone(i+1) && step!==i+1}"
            :aria-current="step===i+1 ? 'step' : undefined">
            <span class="dot">{{ stepDone(i+1) && step!==i+1 ? '✓' : i+1 }}</span>
            <span class="sname">{{ name }}</span>
          </li>
        </ol>
      </div>
      <div class="row task-actions">
        <button @click="copyTask" :disabled="pending.copyTask || pending.delTask || busy">{{ pending.copyTask ? '复制中…' : '复制一份' }}</button>
      </div>
      <p v-if="!task.mine" class="msg">这是其他老师分享的听写，只读；点「复制一份」后可修改。</p>

      <div v-if="step===1">
      <h3>第 1 步 · 听写设置</h3>
      <p class="muted">先定音色和节奏，点音色会试听出声。设置会自动沿用到下一次新建听写，一般不用改。</p>
      <fieldset class="card grouped-settings" :disabled="!task.mine">
        <div class="row wrap"><span>音色</span>
          <button v-for="v in voices" :key="v.voice_id"
            :class="{on:task.settings.voice_id===v.voice_id}"
            :aria-pressed="task.settings.voice_id===v.voice_id"
            @click="pickVoice(v)">{{ v.voice_name }}</button>
          <span v-if="voicesReady && !voices.length" class="muted">
            音色列表还没加载出来，先用当前音色；联网后刷新页面可再试。</span>
        </div>
        <label>每词读 <b>{{ task.settings.repeat }}</b> 遍
          <input type="range" min="1" max="5" step="1" v-model.number="task.settings.repeat" @change="saveSettings"></label>
        <label>遍间停 <b>{{ task.settings.gap_between }}</b> 秒
          <input type="range" min="0" max="5" step="0.5" v-model.number="task.settings.gap_between" @change="saveSettings"></label>
        <label>词后停 <b>{{ task.settings.gap_after }}</b> 秒（书写时间）
          <input type="range" min="1" max="30" step="1" v-model.number="task.settings.gap_after" @change="saveSettings"></label>
        <label>语速 <b>{{ task.settings.speed }}</b> 倍
          <input type="range" min="0.7" max="1.3" step="0.05" v-model.number="task.settings.speed" @change="saveSettings"></label>
        <label><input type="checkbox" class="switch" v-model="task.settings.intro_on" @change="saveSettings"> 片头（开始时读的话）
          <input class="block-input" v-model="task.settings.intro_text" @change="saveSettings"
            :disabled="!task.settings.intro_on"></label>
        <label><input type="checkbox" class="switch" v-model="task.settings.outro_on" @change="saveSettings"> 片尾（结束时读的话）
          <input class="block-input" v-model="task.settings.outro_text" @change="saveSettings"
            :disabled="!task.settings.outro_on"></label>
        <label><input type="checkbox" class="switch" v-model="task.settings.long_word_extra" @change="saveSettings">
          四字成语多停 3 秒</label>
        <p v-if="selectedWords.length" class="muted">按当前设置预计总时长约
          {{ Math.round((task.estimate?.seconds||0)/60*10)/10 }} 分钟</p>
        <p v-else class="muted">选好词语后，这里会估算音频总时长。</p>
      </fieldset>

      </div>

      <div v-if="step===2">
      <h3>第 2 步 · 选照片（可多张）</h3>
      <p class="muted">拍词语表照片上传，识别后到下一步核对；也可以跳过照片，下一步手动加词。
        照片会先在手机上压缩再逐张上传，省流量，拍清楚整页词语即可。</p>
      <p v-if="uploadProgress" class="msg">{{ uploadProgress }}</p>
      <label v-if="task.mine" class="upload" :class="{disabled: pending.upload || busy}">{{ pending.upload ? '上传/识别中，请稍等…' : '📷 拍照 / 上传照片（可多选）' }}
        <input type="file" accept="image/*" multiple hidden @change="uploadPhotos"></label>
      <p v-if="!task.photos.length && !task.mine" class="empty">还没有照片。</p>
      <div class="photos">
        <div v-for="(p,i) in task.photos" :key="p.id" class="photo">
          <img :src="photoUrl(p)" alt="词语表照片" loading="lazy" decoding="async">
          <div class="muted">照片{{ i+1 }} · {{ p.missing ? '照片文件已过期清理' : photoStatus(p) }}</div>
          <div class="row">
            <template v-if="task.mine">
            <button @click="recognize(p)" :disabled="busy">{{ p.status==='done'?'重新识别':'识别' }}</button>
            <button @click="movePhoto(i,-1)" :disabled="i===0" aria-label="照片前移">←</button>
            <button @click="movePhoto(i,1)" :disabled="i===task.photos.length-1" aria-label="照片后移">→</button>
            <button class="danger" @click="delPhoto(p)" :disabled="pending['delPhoto'+p.id]">{{ pending['delPhoto'+p.id] ? '删除中…' : '删除' }}</button>
            </template>
            <button v-if="!p.missing" @click="viewPhoto(p)">看大图</button>
          </div>
          <p v-if="p.error" class="err">{{ p.error }}</p>
        </div>
      </div>
      </div>

      <div v-if="step===3">
      <h3>第 3 步 · 核对词语（已选 {{ selectedWords.length }}/共 {{ task.words.length }} 词）</h3>
      <div v-if="showDupAlert" class="alert">
        发现 {{ task.duplicates.items.length }} 个重复词语：
        {{ task.duplicates.items.map(d=>d.text+'×'+d.count).join('、') }}
        <span v-if="task.duplicates.overlap_warning">重复很多，可能拍照重叠了，请检查。</span>
        <div class="row"><button v-if="task.mine" class="primary" @click="dedupe" :disabled="pending.dedupe">{{ pending.dedupe ? '去重中…' : '去重，每个只留一个' }}</button>
        <button @click="keepDuplicates">全部保留</button></div>
      </div>

      <div class="row wrap">
        <div class="segmented" role="group" aria-label="词语筛选">
        <button :class="{on:filter==='all'}" :aria-pressed="filter==='all'" @click="filter='all'">全部</button>
        <button :class="{on:filter==='poly'}" :aria-pressed="filter==='poly'" @click="filter='poly'">多音字</button>
        <button :class="{on:filter==='modified'}" :aria-pressed="filter==='modified'" @click="filter='modified'">已修改</button>
        <button :class="{on:filter==='suspect'}" :aria-pressed="filter==='suspect'" @click="filter='suspect'">疑似错词</button>
        </div>
        <button @click="showPinyin=!showPinyin">{{ showPinyin?'隐藏拼音':'显示拼音' }}</button>
        <button @click="orderView = orderView==='orig'?'dict':'orig'">
          {{ orderView==='orig'?'看听写顺序':'看原顺序' }}</button>
        <template v-if="task.mine">
        <button @click="selectAll(true)">全选</button><button @click="selectAll(false)">全不选</button>
        <button @click="undo" :disabled="!undoStack.length">撤销</button>
        </template>
      </div>
      <p v-if="task.estimate?.over_50" class="alert">词语超过 50 个，学校听写一次一般四十多个，
        建议勾选本次范围，或到第 4 步开启分段（每段 40 词）。</p>
      <div class="row" v-if="task.mine"><input v-model="newWord" placeholder="手动加一个词" aria-label="手动加一个词" @keyup.enter="addWord">
        <button @click="addWord" :disabled="pending.addWord">{{ pending.addWord ? '添加中…' : '添加' }}</button></div>
      <p class="muted">{{ task.mine ? '橙色字是多音字，点它可以改读音；勾选的是本次要听写的词。'
        : '共享听写只读：可逐词试听已生成的词；要改词或改读音，先复制一份。' }}</p>
      <p v-if="!task.words.length" class="empty">{{ task.mine
        ? '还没有词语。回上一步拍照识别，或在上面手动加一个词。'
        : '还没有词语。' }}</p>
      <p v-else-if="!shownWords.length" class="empty">{{ filter==='poly'
        ? '没有多音字，这批词读音都比较确定。'
        : filter==='modified' ? '还没有改过的词。'
        : filter==='suspect' ? '没有疑似错词，很好。' : '没有符合的词。' }}</p>
      <div v-for="(w,i) in shownWords" :key="w.id" class="word" :class="{dup:isDup(w), off:!w.selected}">
        <div class="word-main">
          <label class="check-hit"><input type="checkbox" :checked="!!w.selected" :disabled="!task.mine"
            :aria-label="'勾选' + w.text"
            @change="patchWord(w,{selected:$event.target.checked?1:0})"></label>
          <span class="idx">{{ orderView==='dict' ? (w.selected ? w.sort_dict+1 : '—') : i+1 }}</span>
          <div class="chars">
            <span v-for="(ch,ci) in w.text" :key="ci" class="char"
              :class="{poly:w.polyphone[ci]}" @click="task.mine && w.polyphone[ci] && pickReading(w,ci)">
              <span v-if="showPinyin" class="py">{{ w.pinyin[ci] }}</span><span class="hz">{{ ch }}</span>
            </span>
          </div>
          <span class="status" :class="w.status">{{ statusText(w) }}</span>
        </div>
        <div v-if="w.suspect||w.auto_corrected||w.modified||w.repeat_override||w.pause_override!=null"
          class="word-tags">
          <span v-if="w.suspect" class="tag red">疑似错词</span>
          <span v-if="w.auto_corrected" class="tag">已自动纠正</span>
          <button v-if="w.auto_corrected && task.mine" class="undo-auto"
            @click="patchWord(w,{undo_auto_correct:true})">撤销纠正</button>
          <span v-if="w.modified" class="tag gray">已改</span>
          <span v-if="w.repeat_override||w.pause_override!=null" class="tag gray">已单独设置</span>
        </div>
        <div class="word-actions">
          <button @click="previewWord(w)" :disabled="pending['preview'+w.id]">{{ pending['preview'+w.id] ? '加载中…' : '试听' }}</button>
          <template v-if="task.mine">
            <button @click="editWord(w)">改词</button>
            <button @click="expandedWord = expandedWord===w.id ? null : w.id">
              {{ expandedWord===w.id ? '收起' : '更多' }}</button>
          </template>
        </div>
        <div v-if="task.mine && expandedWord===w.id" class="word-more">
          <button @click="wordSettings(w)">单独设置遍数/停顿</button>
          <button @click="addAfter(w)">在后面加词</button>
          <button @click="mergeNext(w)">与下一个合并</button>
          <button @click="splitWord(w)">拆分</button>
          <button @click="moveWord(w,-1)">上移</button><button @click="moveWord(w,1)">下移</button>
          <button class="danger" @click="delWord(w)">删除这个词</button>
        </div>
      </div>
      </div>

      <div v-if="step===4">
      <h3>第 4 步 · 批量生成</h3>
      <div class="card summary">
        <p><b>{{ task.title }}</b> · 选中 {{ selectedWords.length }} / 共 {{ task.words.length }} 词</p>
        <ul>
          <li>音色：{{ task.settings.voice_name || task.settings.voice_id }} ·
            每词读 {{ task.settings.repeat }} 遍 · 遍间停 {{ task.settings.gap_between }} 秒 ·
            词后停 {{ task.settings.gap_after }} 秒 · 语速 {{ task.settings.speed }} 倍</li>
          <li>已生成 {{ dictWords.filter(w=>w.status==='done').length }} / {{ dictWords.length }} 词</li>
        </ul>
        <fieldset class="shuffle-box" :disabled="!task.mine">
          <legend>顺序与分段</legend>
          <label><input type="checkbox" class="switch" v-model="task.settings.shuffle" @change="saveSettings">
            打乱顺序</label>
          <button v-if="task.settings.shuffle" @click="reshuffle" :disabled="pending.reshuffle">
            {{ pending.reshuffle ? '打乱中…' : '重新打乱' }}</button>
          <label><input type="checkbox" class="switch" v-model="task.settings.segment_on" @change="saveSettings">
            分段生成，每段 <input type="number" min="5" max="200"
            v-model.number="task.settings.segment_size" aria-label="每段词数" @change="saveSettings"
            :disabled="!task.settings.segment_on" style="width:64px"> 词</label>
          <p class="muted">{{ task.settings.shuffle
            ? '已打乱：下方清单就是听写顺序，导出清单与音频同序。'
            : '开启打乱后下方清单立即变成听写顺序，导出清单与音频同序，可先亲眼确认再生成。' }}
            {{ task.settings.segment_on
            ? '已分段：下方清单按段分组，打乱只在每段内进行，每段导出一个音频。'
            : '默认不分段，全部词语一次生成一个音频；词太多时可开启分段。' }}
            改顺序/分段不需重新生成词语音频，已拼接的需回第 5 步重新拼接。</p>
        </fieldset>
      </div>
      <div class="row wrap actions">
        <button class="primary big" @click="generate" :disabled="busy || pending.generate || !task.mine || !dictWords.length">
          {{ pending.generate ? '批量生成中，请稍等…'
             : dictWords.length && dictWords.every(w=>w.status==='done') ? '全部已生成（可重新生成）'
             : dictWords.some(w=>w.status==='done') ? '继续生成未完成的词' : '批量生成词语音频' }}</button>
      </div>
      <p v-if="!task.mine" class="muted">共享听写只读，复制一份后才能生成。</p>
      <p v-if="genMsg" class="msg">{{ genMsg }}</p>
      <h4>词语清单（听写顺序；逐词试听，橙色多音字点一下可改读音，改完点「重新生成」）</h4>
      <template v-for="(w,i) in dictWords" :key="w.id">
      <div v-if="task.settings.segment_on && (i===0 || dictWords[i-1].segment_no !== w.segment_no)"
        class="segment-head">第 {{ w.segment_no }} 段 · 本段
        {{ dictWords.filter(x=>x.segment_no===w.segment_no).length }} 词</div>
      <div class="word">
        <div class="word-main">
          <span class="idx">{{ i+1 }}</span>
          <div class="chars">
            <span v-for="(ch,ci) in w.text" :key="ci" class="char" :class="{poly:w.polyphone[ci]}"
              @click="task.mine && w.polyphone[ci] && pickReading(w,ci)">
              <span class="py">{{ w.pinyin[ci] }}</span><span class="hz">{{ ch }}</span>
            </span>
          </div>
          <span class="status" :class="w.status">{{ statusText(w) }}</span>
        </div>
        <div class="word-actions">
          <button @click="previewWord(w)" :disabled="pending['preview'+w.id] || pending['regen'+w.id]">
            {{ pending['preview'+w.id] ? '加载中…' : '试听' }}</button>
          <button v-if="task.mine" @click="regenWord(w)" :disabled="pending['regen'+w.id] || pending['preview'+w.id]">
            {{ pending['regen'+w.id] ? '生成中…' : '重新生成' }}</button>
        </div>
      </div>
      </template>
      <p v-if="!dictWords.length" class="empty">还没有选中词语，回上一步勾选。</p>
      </div>

      <div v-if="step===5">
      <h3>第 5 步 · 拼接完成</h3>
      <p v-if="hasStaleExport" class="alert stale-alert" role="alert">
        <b>待重新拼接：</b>
        <template v-if="exportsList.some(e=>!e.missing)">
          这是<b>上次拼接</b>的音频，读音已升级或内容已变更，可能和当前清单对不上。
          <template v-if="task.mine">请点下方「重新拼接整段语音」更新，重新拼接后才会恢复「已生成」。</template>
          <template v-else>要更新请先点上方「复制一份」，在副本里重新拼接。</template>
        </template>
        <template v-else>
          {{ exportsList.some(e=>e.corrupt)
            ? '上次拼接的音频文件已损坏，播不了也下载不了。'
            : '上次拼接的音频文件已过期清理。' }}
          <template v-if="task.mine">请点下方「重新拼接整段语音」，重新拼接后才会恢复「已生成」。</template>
          <template v-else>要重新拼接请先点上方「复制一份」。</template>
        </template>
        <template v-if="task.mine && !selectedWords.length">
          <br>现在还没有选中词语，先回第 3 步勾选要听写的词，再生成和拼接。
          <button @click="goStep(3)">回第 3 步勾选</button>
        </template>
        <template v-else-if="task.mine && notDoneWords.length">
          <br>还差 {{ notDoneWords.length }} 个词没生成，先回第 4 步批量生成，
          生成完再回来重新拼接（直接拼接会失败）。
          <button @click="goStep(4)">回第 4 步生成</button>
        </template>
      </p>
      <p v-else-if="task.mine && !selectedWords.length" class="alert" role="alert">
        还没有选中词语，先回第 3 步勾选要听写的词，再生成和拼接。
        <button @click="goStep(3)">回第 3 步勾选</button>
      </p>
      <p v-else-if="task.mine && notDoneWords.length" class="alert" role="alert">
        还差 {{ notDoneWords.length }} 个词没生成，先回第 4 步批量生成，
        生成完再回来拼接（直接拼接会失败）。
        <button @click="goStep(4)">回第 4 步生成</button>
      </p>
      <div class="card summary">
        <p><b>{{ task.title }}</b></p>
        <ul>
          <li>词语：选中 {{ selectedWords.length }} / 共 {{ task.words.length }} 词</li>
          <li>音色：{{ task.settings.voice_name || task.settings.voice_id }}</li>
          <li>节奏：每词读 {{ task.settings.repeat }} 遍 · 遍间停 {{ task.settings.gap_between }} 秒 ·
            词后停 {{ task.settings.gap_after }} 秒 · 语速 {{ task.settings.speed }} 倍</li>
          <li>片头：{{ task.settings.intro_on ? '「' + task.settings.intro_text + '」' : '关' }} ·
            片尾：{{ task.settings.outro_on ? '「' + task.settings.outro_text + '」' : '关' }}</li>
          <li>顺序：{{ task.settings.shuffle ? '已打乱（清单同序）' : '原顺序' }} ·
            分段：{{ task.settings.segment_on ? '每段 ' + task.settings.segment_size + ' 词' : '不分段，一次生成' }}</li>
          <li>预计总时长约 {{ Math.round((task.estimate?.seconds||0)/60*10)/10 }} 分钟 ·
            本次大约要合成 {{ task.estimate?.est_chars||0 }} 个字</li>
          <li>音频文件预计约 {{ fmtMB(task.estimate?.est_bytes) }}（MP3）</li>
        </ul>
        <details>
          <summary>词语清单（听写顺序，与音频一一对应，共 {{ dictWords.length }} 词）</summary>
          <p class="wordpreview">{{ dictWords.map(w=>w.text).join('、') || '还没有选中词语，回第 3 步勾选' }}</p>
        </details>
      </div>
      <div class="card" v-if="task.mine">
        <div class="row wrap"><span>谁能看到这次听写</span>
          <select v-model="task.visibility" @change="trackEdit(patchTask({visibility:task.visibility}))">
            <option value="private">仅自己</option><option value="specified">指定老师</option>
            <option value="all">全部老师</option></select>
          <template v-if="task.visibility==='specified'">
            <label v-for="t in teachers.filter(t=>t.id!==user.id)" :key="t.id" class="share-label">
              <input type="checkbox" :checked="task.shared_with.includes(t.id)"
                @change="toggleShare(t.id,$event.target.checked)">{{ t.display_name||t.username }}</label>
          </template>
        </div>
        <p v-if="task.visibility==='specified' && teachersReady
            && !teachers.some(t=>t.id!==user.id)" class="err">
          还没有其他老师账号，指定不了人；先选「仅自己」或「全部老师」。</p>
        <p class="muted">分享给其他老师后，对方只能查看和复制，不能修改你的原件。</p>
      </div>
      <p v-if="!task.mine" class="muted">这是共享听写：可以直接播放、下载和导出清单；
        要重新拼接，请先点上方「复制一份」。</p>
      <div class="actions-col">
        <button class="big action-main" @click="exportAudio"
          :class="{primary: !exportsList.length || task.status!=='exported'}"
          :disabled="busy || pending.export || !task.mine
            || !selectedWords.length || notDoneWords.length > 0">
          {{ pending.export ? '拼接中，请稍等…'
             : exportsList.length ? '重新拼接整段语音' : '拼接整段语音' }}</button>
      </div>
      <p v-if="genMsg" class="msg">{{ genMsg }}</p>

      <div class="card player-card">
        <h4 class="player-title">直接播放{{ exportsList.length > 1 ? '（分段）' : '' }}</h4>
        <div v-if="exportsList.length > 1" class="row wrap seg-row">
          <button v-for="e in exportsList" :key="e.id"
            :class="{on: selectedExport && e.id===selectedExport.id}"
            :aria-pressed="!!selectedExport && e.id===selectedExport.id"
            :disabled="e.missing" @click="pickExport(e)">
            第{{ e.segment_no }}段（{{ e.word_count }}词）{{ e.corrupt ? '·已损坏' : e.missing ? '·已过期' : '' }}</button>
        </div>
        <template v-if="selectedExport && !selectedExport.missing">
          <p class="filename">{{ selectedExport.display_name }}
            <span class="muted">· {{ selectedExport.word_count }} 词 · {{ fmtMB(selectedExport.size_bytes) }}</span></p>
          <audio ref="fullPlayer" preload="metadata" playsinline
            :src="exportPlayUrl(selectedExport)"
            @loadedmetadata="onPlayerMeta" @timeupdate="onPlayerTime"
            @play="playerPlaying=true" @pause="playerPlaying=false"
            @ended="onPlayerEnded" @error="onPlayerError"></audio>
          <div class="player-row">
            <button class="primary play-btn" @click="toggleFullPlay"
              :aria-label="playerPlaying ? '暂停' : '播放'">
              {{ playerPlaying ? '❚❚ 暂停' : '▶ 播放' }}</button>
            <span class="player-time">{{ fmtTime(playerTime) }} / {{ fmtTime(playerDuration) }}</span>
          </div>
          <input class="seek" type="range" min="0" step="0.1"
            :max="playerDuration || 0" :value="playerTime"
            :disabled="!playerDuration" aria-label="播放进度，可拖动"
            @input="onSeekInput" @change="onSeekChange">
          <div class="row wrap rate-row"><span class="muted">倍速</span>
            <div class="segmented" role="group" aria-label="播放倍速">
            <button v-for="r in [0.75, 1, 1.25]" :key="r"
              :class="{on: playerRate===r}" :aria-pressed="playerRate===r"
              @click="setPlayerRate(r)">{{ r }}×</button>
            </div>
            <span class="muted">拖动进度条可跳到任意位置，不用重新下载整段</span>
          </div>
        </template>
        <p v-else-if="exportsList.length" class="err">
          {{ exportsList.some(e=>e.corrupt)
            ? '音频文件已损坏，请点上方「重新拼接整段语音」后再播放下载。'
            : '音频文件已过期清理，请点上方「重新拼接」后再播放。' }}</p>
        <p v-else class="muted">还没有拼接音频。先点上方「拼接整段语音」，
          拼接成功后这里就能直接播放、拖进度、调倍速。</p>
      </div>

      <div class="row wrap actions">
        <a v-if="selectedExport && !selectedExport.missing" class="action-link"
          :href="exportUrl(selectedExport)" :download="selectedExport.display_name">
          <button class="primary big action-sub">下载 MP3{{ exportsList.length > 1 ? '（当前段）' : '' }} / 转发</button></a>
        <button v-else class="big action-sub" disabled>下载 MP3（先拼接）</button>
        <button class="big action-sub" @click="openWordlist"
          :disabled="!dictWords.length">查看清单（答案）</button>
        <button class="big action-sub" @click="downloadWordlist"
          :disabled="pending.wordlist || !dictWords.length">
          {{ pending.wordlist ? '导出中…' : '导出清单 txt（' + (wlPinyin ? '带拼音' : '不带拼音') + '）' }}</button>
      </div>
      <p v-if="isWeChat" class="alert">你正在微信里打开：点「下载 MP3」可能没反应。
        请点右上角「…」选择「在浏览器打开」后再下载，或长按下载按钮转发给自己或家长。</p>
      </div>

      <!-- 查看清单：应用内看/复制，不用打开 txt（手机浏览器易乱码） -->
      <div v-if="showWordlist" class="sheet-mask" @click.self="showWordlist=false">
        <div class="sheet wl-sheet" role="dialog" aria-label="词语清单">
          <div class="sheet-head"><b>{{ task.title }} · 词语清单</b>
            <div class="muted">共 {{ dictWords.length }} 词，与听写音频同序{{ task.settings.shuffle ? '（已打乱）' : '' }}</div>
          </div>
          <div class="row wrap wl-toggle segmented" role="group" aria-label="清单版本">
            <button :class="{on: wlPinyin}" :aria-pressed="wlPinyin" @click="wlPinyin=true">带拼音（家长检查）</button>
            <button :class="{on: !wlPinyin}" :aria-pressed="!wlPinyin" @click="wlPinyin=false">不带拼音（学生）</button>
          </div>
          <div class="wl-list">
            <template v-for="(w,i) in dictWords" :key="w.id">
              <div v-if="task.settings.segment_on && (i===0 || dictWords[i-1].segment_no !== w.segment_no)"
                class="segment-head">第 {{ w.segment_no }} 段 · 本段 {{ dictWords.filter(x=>x.segment_no===w.segment_no).length }} 词</div>
              <div class="wl-row">
                <span class="idx">{{ i+1 }}.</span>
                <span class="chars">
                  <span v-for="(ch,ci) in w.text" :key="ci" class="char">
                    <span v-if="wlPinyin" class="py">{{ w.pinyin[ci] || '' }}</span>
                    <span class="hz">{{ ch }}</span>
                  </span>
                </span>
                <span v-if="wlPinyin" class="muted wl-py">{{ w.pinyin.join(' ') }}</span>
              </div>
            </template>
            <p v-if="!dictWords.length" class="muted">还没有选中词语，回第 3 步勾选。</p>
          </div>
          <button class="primary sheet-btn" @click="copyWordlist"
            :disabled="pending.copyWordlist || !dictWords.length">
            {{ pending.copyWordlist ? '复制中…' : '复制清单文本（发微信群）' }}</button>
          <button class="sheet-btn" @click="downloadWordlist"
            :disabled="pending.wordlist || !dictWords.length">
            {{ pending.wordlist ? '导出中…' : '导出清单 txt' }}</button>
          <button class="sheet-btn sheet-cancel" @click="showWordlist=false">关闭</button>
        </div>
      </div>

      <div v-if="readingPick" class="reading-sheet">
        <span>「{{ readingPick.word.text }}」中「{{ readingPick.word.text[readingPick.ci] }}」读哪个？</span>
        <div class="row wrap">
          <button v-for="c in readingPick.cands" :key="c" class="primary big"
            :disabled="pending.applyReading"
            @click="applyReading(c)">{{ c }}</button>
          <button class="big" @click="readingPick=null">取消</button>
        </div>
      </div>

      <nav class="stepbar">
        <button v-if="step>1" class="step-prev" @click="prevStep" :disabled="busy || pending.stepNav">← 上一步</button>
        <span class="sp"></span>
        <span class="muted">{{ step }} / 5</span>
        <span class="sp"></span>
        <button v-if="step<5" class="primary big" @click="nextStep" :disabled="busy || pending.stepNav">
          {{ pending.stepNav ? '保存中…' : ['下一步：选照片','下一步：核对词语','下一步：批量生成','下一步：拼接完成'][step-1] + ' →' }}</button>
        <button v-else class="primary big" @click="finishFromStep5" :disabled="busy || pending.stepNav">
          {{ pending.stepNav ? '保存中…' : '完成，回首页' }}</button>
      </nav>

      <!-- 待重新拼接时点完成不能静默回首页：先让老师明确选现在拼还是稍后 -->
      <div v-if="showStaleFinishConfirm" class="sheet-mask" @click.self="showStaleFinishConfirm=false">
        <div class="sheet" role="alertdialog" aria-modal="true" aria-label="待重新拼接确认">
          <div class="sheet-head"><b>还没重新拼接</b>
            <div class="muted">现在回首页，这次听写会显示「待重新拼接」，不会显示「已生成」。</div>
          </div>
          <button v-if="!selectedWords.length" class="primary sheet-btn"
            @click="showStaleFinishConfirm=false; goStep(3)">先回第 3 步勾选词语</button>
          <button v-else-if="notDoneWords.length" class="primary sheet-btn"
            @click="showStaleFinishConfirm=false; goStep(4)">
            先回第 4 步生成还差的 {{ notDoneWords.length }} 个词</button>
          <button v-else class="primary sheet-btn" @click="confirmStaleReexport"
            :disabled="busy || pending.export">现在重新拼接</button>
          <button class="sheet-btn" @click="confirmStaleFinishHome">先回首页</button>
          <button class="sheet-btn sheet-cancel" @click="showStaleFinishConfirm=false">留在本页</button>
        </div>
      </div>
    </section>

    <!-- 词语库 -->
    <section v-if="view==='wordbook' && user.role!=='admin'">
      <h2 class="large-title">词语库</h2>
      <p class="muted large-sub">以后拍照识别时，会自动按这里的改法纠正</p>
      <div class="grouped">
      <div v-for="b in shownWordbook" :key="b.id" class="card row wrap">
        <span>{{ bookText(b) }}</span>
        <span class="tag gray">{{ b.scope==='shared'?'共享':'个人' }}</span>
        <span class="muted">命中 {{ b.hits }} 次</span><span class="sp"></span>
        <button v-if="user.role==='admin' && b.scope==='personal'" @click="promote(b)">升为共享</button>
        <button class="danger" @click="delBook(b)">删除</button>
      </div>
      </div>
      <p v-if="!wordbookLoaded && !wordbook.length" class="empty">正在读取词语库…</p>
      <p v-else-if="wordbookLoaded && !wordbook.length" class="empty">还没有词条。校对时改词、改读音会自动记进来。</p>
      <button v-if="wordbook.length > bookLimit" class="big" @click="bookLimit += 100">
        显示更多（共 {{ wordbook.length }} 条，已显示 {{ shownWordbook.length }} 条）</button>
    </section>

    <!-- 管理 -->
    <section v-if="view==='admin' && user.role==='admin'">
      <h2 class="large-title">管理</h2>
      <p class="muted large-sub">管理员只管理账号和日常配置，不生成听写音频。</p>
      <h3 class="section-head">MiniMax 密钥</h3>
      <div class="card">
        <p v-if="!adminLoaded" class="muted">正在读取配置…</p>
        <p v-else-if="minimaxKey?.configured">当前状态：已配置 {{ minimaxKey.masked }}
          （来源：{{ minimaxKey.source==='env' ? '环境变量' : '页面填写' }}）
          <span class="muted" v-if="minimaxKey.updated_at && minimaxKey.source==='page'">
            · {{ minimaxKey.updated_by || '' }} 于 {{ minimaxKey.updated_at.slice(0,16).replace('T',' ') }} 更新</span></p>
        <p v-else-if="minimaxKey" class="err">当前状态：未配置，识别和语音合成还不能用，请在下面填写密钥。</p>
        <p v-else class="err">配置没读出来，请刷新页面再试。</p>
        <p v-if="minimaxKey?.decrypt_error" class="err">页面保存的密钥无法解密（主密钥文件可能丢失），请重新填写。</p>
        <p v-if="minimaxKey?.source==='env'" class="muted">环境变量已配置密钥，优先级最高；页面填写的密钥在去掉环境变量后才生效。</p>
        <div class="row wrap">
          <input v-model="minimaxKeyInput" type="password" autocomplete="off"
            placeholder="粘贴 MiniMax 密钥（国内站）" aria-label="MiniMax 密钥" style="flex:1;min-width:min(220px,100%)">
          <button class="primary" @click="saveMinimaxKey" :disabled="busy || !minimaxKeyInput.trim()">保存</button>
          <button @click="testMinimaxKey" :disabled="busy">测试连接</button>
          <button v-if="minimaxKey?.page_configured" class="danger" @click="clearMinimaxKey" :disabled="busy">清除页面密钥</button>
        </div>
        <p class="muted">密钥加密保存在服务器数据库里，页面不回显完整密钥。换密钥直接粘贴新的保存即可。</p>
        <p v-if="keyMsg" :class="keyOk ? 'msg' : 'err'">{{ keyMsg }}</p>
      </div>
      <h3 class="section-head">音色列表</h3>
      <div class="card">
        <p v-if="voicesCache">服务器已缓存 {{ voicesCache.voices?.length || 0 }} 个系统音色
          <span class="muted">· 更新于 {{ (voicesCache.updated_at||'').slice(0,16).replace('T',' ') }}
          {{ voicesCache.stale ? '· 刷新失败，正在用旧缓存' : '' }}</span></p>
        <p v-else class="muted">音色列表缓存在服务器上，7 天内不重复请求 MiniMax。</p>
        <button @click="refreshVoices" :disabled="busy">手动刷新音色列表</button>
      </div>
      <h3 class="section-head">账号管理</h3>
      <div class="admin-form"><input v-model="newUser.username" placeholder="用户名（老师登录用）" aria-label="新老师用户名">
        <input v-model="newUser.password" placeholder="初始密码（至少 6 位）" aria-label="新老师初始密码，至少 6 位">
        <input v-model="newUser.display_name" placeholder="显示名（如：王老师）" aria-label="新老师显示名">
        <button class="primary big" @click="createUser" :disabled="pending.createUser">{{ pending.createUser ? '创建中…' : '创建老师账号' }}</button></div>
      <div class="grouped">
      <div v-for="u in adminUsers" :key="u.id" class="card row wrap">
        <span>{{ u.display_name||u.username }}（{{ u.username }} · {{ u.role==='admin' ? '管理员' : '老师' }}）</span>
        <span class="badge" :class="u.active?'ok':'draft'">{{ u.active?'启用':'停用' }}</span><span class="sp"></span>
        <button @click="resetPw(u)" :disabled="pending['resetPw'+u.id] || pending['toggleUser'+u.id]">重置密码</button>
        <button @click="toggleUser(u)" :disabled="pending['toggleUser'+u.id] || pending['resetPw'+u.id]">{{ u.active?'停用':'启用' }}</button>
      </div>
      </div>
      <h3 class="section-head">共享词语库</h3>
      <div class="card">
        <div class="row wrap">
          <div class="segmented" role="group" aria-label="词条筛选">
          <button :class="{on:adminBookFilter==='personal'}"
            :aria-pressed="adminBookFilter==='personal'"
            @click="adminBookFilter='personal'">待升共享（{{ pendingAdminWordbook.length }}）</button>
          <button :class="{on:adminBookFilter==='all'}"
            :aria-pressed="adminBookFilter==='all'"
            @click="adminBookFilter='all'">全部词条（{{ wordbook.length }}）</button>
          </div>
          <button @click="loadWordbook">刷新</button>
        </div>
        <div v-for="b in shownAdminWordbook" :key="b.id" class="row wrap">
          <span>{{ bookText(b) }}</span>
          <span class="tag gray">{{ b.scope==='shared' ? '共享' : '个人' }}</span>
          <span v-if="b.username" class="muted">{{ b.username }}</span>
          <span class="muted">命中 {{ b.hits }} 次</span><span class="sp"></span>
          <button v-if="b.scope==='personal'" @click="promote(b)"
            :disabled="pending['promote'+b.id] || pending['delBook'+b.id]">升为共享</button>
          <button class="danger" @click="delBook(b)"
            :disabled="pending['delBook'+b.id] || pending['promote'+b.id]">删除</button>
        </div>
        <button v-if="adminWordbook.length > bookLimit" @click="bookLimit += 100">
          显示更多（共 {{ adminWordbook.length }} 条）</button>
        <p v-if="adminLoaded && !adminWordbook.length" class="muted">
          {{ adminBookFilter==='personal' ? '没有待升为共享的个人词条。' : '还没有词条。' }}</p>
      </div>
      <h3 class="section-head">服务器日志</h3>
      <div class="card">
        <div class="row wrap">
          <select v-model="logLevel">
            <option value="">全部级别</option><option>INFO</option>
            <option>WARNING</option><option>ERROR</option>
          </select>
          <button @click="loadLogs" :disabled="pending.loadLogs">
            {{ pending.loadLogs ? '读取中…' : '刷新日志' }}</button>
          <button @click="copyLogs" :disabled="!adminLogs.length">复制日志</button>
          <span class="muted" v-if="adminLogs.length">最近 {{ adminLogs.length }} 行</span>
        </div>
        <div v-if="logToken" class="row wrap">
          <input :value="logLink" readonly aria-label="日志链接" style="flex:1;min-width:min(220px,100%)"
            @focus="$event.target.select()">
          <button @click="copyLogLink">复制日志链接</button>
          <button class="danger" @click="regenLogToken" :disabled="pending.regenLogToken">
            重新生成令牌</button>
        </div>
        <p class="muted">把日志链接发给可乐，它就能直接读日志排查问题；重新生成后旧链接立即失效。</p>
        <pre class="logbox">{{ adminLogs.join('\n') || '点「刷新日志」读取最近日志' }}</pre>
      </div>
      <h3 class="section-head">用量</h3>
      <div class="card" v-if="adminUsage">
        <div class="usage-grid">
          <div><b>{{ adminUsage.summary?.today?.tts?.chars || 0 }}</b><span>今日合成字数</span></div>
          <div><b>{{ adminUsage.summary?.today?.vision?.calls || 0 }}</b><span>今日识别次数</span></div>
          <div><b>{{ adminUsage.summary?.week?.tts?.chars || 0 }}</b><span>近 7 天合成字数</span></div>
          <div><b>{{ adminUsage.summary?.month?.tts?.chars || 0 }}</b><span>近 30 天合成字数</span></div>
        </div>
        <div v-for="(r,i) in adminUsage.by_user" :key="i" class="row wrap">
          <span>{{ r.username || '已删除账号' }}</span>
          <span class="tag gray">{{ r.kind==='tts' ? '语音合成' : r.kind==='vision' ? '照片识别' : '其他' }}</span>
          <span class="sp"></span>
          <span class="muted">近 30 天 {{ r.kind==='vision' ? r.calls + ' 次' : r.chars + ' 字' }}</span>
        </div>
        <p v-if="!adminUsage.by_user?.length" class="muted">近 30 天还没有用量。</p>
      </div>
    </section>
  </template>
</div>
</template>
<script>
// 主题：模块加载时同步读 localStorage 并写到 <html>，首屏不闪烁。
// data-theme 存解析后的有效外观（light/dark），跟随系统时监听系统变化。
const THEME_KEY = 'dictation-theme-mode', ACCENT_KEY = 'dictation-accent'
const THEME_MODES = ['system', 'light', 'dark']
const ACCENTS = ['blue', 'teal', 'orange', 'violet']
function storedTheme() {
  let mode = 'system', accent = 'blue'
  try {
    const m = localStorage.getItem(THEME_KEY), a = localStorage.getItem(ACCENT_KEY)
    if (THEME_MODES.includes(m)) mode = m
    if (ACCENTS.includes(a)) accent = a
  } catch (e) { /* 隐私模式读不到就用默认 */ }
  return { mode, accent }
}
function applyThemeAttrs(mode, accent) {
  const dark = mode === 'dark' || (mode === 'system'
    && window.matchMedia?.('(prefers-color-scheme: dark)').matches)
  document.documentElement.dataset.theme = dark ? 'dark' : 'light'
  document.documentElement.dataset.accent = accent
}
const _initTheme = storedTheme()
applyThemeAttrs(_initTheme.mode, _initTheme.accent)
export default {
  data: () => ({
    user: JSON.parse(localStorage.getItem('user') || 'null'),
    token: localStorage.getItem('token') || '',
    view: (() => { try {
      return JSON.parse(localStorage.getItem('user') || 'null')?.role === 'admin' ? 'admin' : 'home'
    } catch (e) { return 'home' } })(),
    err: '', msg: '', busyCount: 0, expandedWord: null,
    loginForm: { username: '', password: '' },
    showPw: false, pwErr: '', pwForm: { old: '', new: '', new2: '' },
    showTheme: false, themeMode: _initTheme.mode, accent: _initTheme.accent,
    themeModes: [{ id: 'system', name: '跟随系统' }, { id: 'light', name: '浅色' },
      { id: 'dark', name: '深色' }],
    accents: [{ id: 'blue', name: 'iOS 蓝', color: '#006fe0' },
      { id: 'teal', name: '青绿', color: '#0e7c86' },
      { id: 'orange', name: '暖橙', color: '#b85a00' },
      { id: 'violet', name: '紫罗兰', color: '#8e44c8' }],
    needSetup: false, setupChecked: false, setupTokenRequired: false,
    tasksLoaded: false, tasksHasMore: false, wordbookLoaded: false, adminLoaded: false,
    voicesReady: false, teachersReady: false, sheetLoadErr: false,
    setupForm: { username: '', password: '', password2: '', setup_token: '' },
    minimaxKey: null, minimaxKeyInput: '', keyMsg: '', keyOk: false,
    tasks: [], search: '', usage: null, task: null, teachers: [],
    sheetTask: null, sheetDetail: null,
    voices: [], filter: 'all', showPinyin: true, orderView: 'orig',
    newWord: '', readingPick: null, genMsg: '', exportsList: [],
    showWordlist: false, wlPinyin: true, showStaleFinishConfirm: false,
    wordbook: [], adminBookFilter: 'personal', adminUsers: [], adminUsage: null, adminLogs: [], logLevel: '', logToken: '',
    newUser: { username: '', password: '', display_name: '' },
    undoStack: [], dupKeepSigs: {}, step: 1, stepNames: ['听写设置', '选照片', '核对词语', '批量生成', '拼接完成'],
    pending: {}, playFallback: null, loadingText: '', openingTaskId: null,
    uploadProgress: '', bookLimit: 100,
    playerExportId: null, playerPlaying: false, playerTime: 0,
    nowPlaying: null, barPlaying: false, barTime: 0, barDuration: 0, barSeeking: false,
    playerDuration: 0, playerRate: 1, playerSeeking: false,
    voicesCache: null,
    isWeChat: /MicroMessenger/i.test(navigator.userAgent),
  }),
  computed: {
    busy() { return this.busyCount > 0 },
    // 功能框操作互斥（审查第3轮）：复制/删除/改名/分享/播放任一进行中，
    // 其余按钮禁用，不能复制途中又点删除、分享保存途中又改名互相打架
    sheetBusy() {
      // 分享保存本身不算：连勾多位老师靠队列串行，不能勾一位就禁用其余
      return !!(this.pending.sheetCopy || this.pending.sheetDelete
        || (this.sheetTask && this.pending['rename' + this.sheetTask.id]))
    },
    logLink() {
      return location.origin + '/api/admin/logs?lines=200&token=' + this.logToken
    },
    pendingAdminWordbook() {
      // 个人词条升共享后又被老师改过（内容与共享不一致）要重新出现在待升列表
      const shared = new Map(this.wordbook.filter(b => b.scope === 'shared')
        .map(b => [b.kind + '\u0000' + b.wrong, b]))
      return this.wordbook.filter(b => {
        if (b.scope !== 'personal') return false
        const sh = shared.get(b.kind + '\u0000' + b.wrong)
        return !sh || sh.correct !== b.correct || (sh.reading || '') !== (b.reading || '')
      })
    },
    adminWordbook() {
      const rows = this.adminBookFilter === 'personal'
        ? [...this.pendingAdminWordbook] : [...this.wordbook]
      return rows.sort((a, b) => (a.scope === b.scope ? 0 : a.scope === 'personal' ? -1 : 1))
    },
    selectedWords() { return (this.task?.words || []).filter(w => w.selected) },
    // 第 5 步缺口（审查修复第2轮）：还有未生成词时只引导拼接必然失败，
    // 要分清是回第 4 步生成、回第 3 步勾选，还是只差重新拼接
    notDoneWords() { return this.dictWords.filter(w => w.status !== 'done') },
    hasStaleExport() {
      // 后端按有效状态对账给 has_stale_export；本地 exportsList 兜底，
      // 避免轻量刷新/旧响应少字段时第 5 步又把旧音频当已完成。
      return !!this.task && this.task.status !== 'exported'
        && (!!this.task.has_stale_export || this.exportsList.length > 0)
    },
    selectedExport() {
      const cur = this.exportsList.find(e => e.id === this.playerExportId)
      if (cur && !cur.missing) return cur
      return this.exportsList.find(e => !e.missing) || cur
        || this.exportsList[0] || null
    },
    playBar() {
      // 底部播放条只在第 5 步之外（首页长按等，审查修复第5轮复查）：
      // alex 已定口径第 5 步只留播放卡，不能两套暂停/进度同时出现。
      // 进任务/切步都会先停声（openTask/goStep 的 stopPlayer），
      // 这里再加守卫兜底：万一整段播放状态残留到第 5 步，也不叠加
      // 显示；watch 里进第 5 步会把残留播放停掉，声音与控件不脱节。
      if (this.view === 'task' && this.step === 5) return null
      if (this.nowPlaying) return { mode: 'sheet', title: this.nowPlaying.title,
        playing: this.barPlaying, time: this.barTime, duration: this.barDuration }
      return null
    },
    // 「全部保留」记住决定（审查修复第5轮）：同一听写、同一组重复词
    // 不再反复弹提示（刷新/估算回填也不重现）；重复组合变了（新加
    // 重复词）才重新提示。记在本机（按账号+听写隔离），刷新页面也不反复提示。
    dupSig() {
      return (this.task?.duplicates?.items || [])
        .map(d => d.text + '×' + d.count).sort().join('、')
    },
    dupKept() {
      if (!this.task || !this.dupSig) return false
      if (this.dupKeepSigs[this.task.id] === this.dupSig) return true
      // 刷新页面后也记得（本机存储按账号+听写隔离，换账号不串）
      try {
        return localStorage.getItem(
          'dup-keep-' + this.user?.id + '-' + this.task.id) === this.dupSig
      } catch (e) { return false }
    },
    showDupAlert() {
      return !!this.task?.duplicates?.items?.length && !this.dupKept
    },
    shownWordbook() { return this.wordbook.slice(0, this.bookLimit) },
    shownAdminWordbook() { return this.adminWordbook.slice(0, this.bookLimit) },
    dupTexts() {
      return new Set((this.task?.duplicates?.items || []).map(d => d.text))
    },
    dictWords() {
      return this.selectedWords.slice().sort((a, b) =>
        (a.sort_dict ?? a.sort_orig ?? 0) - (b.sort_dict ?? b.sort_orig ?? 0))
    },
    wordlistText() {
      // 与后端 wordlist.txt 同格式：dictWords 即听写顺序，复制/导出/音频三者同序
      const ws = this.dictWords
      const lines = [`${this.task?.title || ''} 词语清单（共${ws.length}词，与听写音频同序）`, '']
      let seg = null
      ws.forEach((w, i) => {
        if (this.task?.settings?.segment_on && w.segment_no !== seg) {
          seg = w.segment_no
          lines.push(`—— 第${seg}段 ——`)
        }
        const py = this.wlPinyin ? (w.pinyin || []).join(' ') : ''
        lines.push(`${i + 1}. ${w.text}` + (py ? `（${py}）` : ''))
      })
      return lines.join('\n')
    },
    shownWords() {
      let ws = [...(this.task?.words || [])]
      if (this.orderView === 'dict') ws.sort((a, b) =>
        (b.selected - a.selected) ||
        (a.selected ? (a.sort_dict ?? 9999) - (b.sort_dict ?? 9999) : a.sort_orig - b.sort_orig))
      else ws.sort((a, b) => a.sort_orig - b.sort_orig)
      if (this.filter === 'poly') ws = ws.filter(w => Object.keys(w.polyphone).length)
      if (this.filter === 'modified') ws = ws.filter(w => w.modified || w.auto_corrected)
      if (this.filter === 'suspect') ws = ws.filter(w => w.suspect)
      return ws
    },
  },
  watch: {
    step(n) {
      // 进第 5 步只留播放卡（审查修复第5轮）：残留的首页整段播放
      // 在这里停掉，不能只藏播放条、声音还在播却没暂停控件
      if (n === 5 && this.nowPlaying) this.stopNowPlaying()
    },
    exportsList(newList, oldList) {
      // 重新拼接后导出 id 全换：播放器切到新文件并清进度，不播旧文件；
      // 同一批导出刷新（改可见范围等）id 不变，不打断正在播的进度
      const ids = l => (l || []).map(e => e.id).join(',')
      if (ids(newList) !== ids(oldList)) {
        this.stopFullPlayer()
        this.playerExportId = (newList.find(e => !e.missing) || newList[0])?.id ?? null
        this.playerTime = 0; this.playerDuration = 0
      }
    },
  },
  mounted() {
    this._onPageHide = () => this.stopPlayer()
    window.addEventListener('pagehide', this._onPageHide)
    this._mqDark = window.matchMedia?.('(prefers-color-scheme: dark)')
    this._onSysTheme = () => { if (this.themeMode === 'system')
      applyThemeAttrs(this.themeMode, this.accent) }
    if (this._mqDark?.addEventListener)
      this._mqDark.addEventListener('change', this._onSysTheme)
    else this._mqDark?.addListener?.(this._onSysTheme)  // 老 Safari
    // 另一标签页改了主题，本页同步（localStorage 是同一份持久化）
    this._onThemeStorage = e => {
      // 另一标签页清除/写坏主题键时同步回默认（审查第3轮），
      // 不能本页留着旧深色、刷新后又变浅色对不上
      if (e.key === THEME_KEY)
        this.themeMode = THEME_MODES.includes(e.newValue) ? e.newValue : 'system'
      else if (e.key === ACCENT_KEY)
        this.accent = ACCENTS.includes(e.newValue) ? e.newValue : 'blue'
      else return
      applyThemeAttrs(this.themeMode, this.accent)
    }
    window.addEventListener('storage', this._onThemeStorage)
    if (this.user?.role === 'admin') { this.view = 'admin'; this.loadAdmin() }
    else if (this.user) { this.view = 'home'; this.loadTasks() }
    else this.api('/api/setup/status')
      .then(d => { this.needSetup = !!d.need_setup; this.setupTokenRequired = !!d.setup_token_required; this.setupChecked = true })
      .catch(() => { this.setupChecked = true })
  },
  beforeUnmount() {
    window.removeEventListener('pagehide', this._onPageHide)
    window.removeEventListener('storage', this._onThemeStorage)
    if (this._mqDark?.removeEventListener)
      this._mqDark.removeEventListener('change', this._onSysTheme)
    else this._mqDark?.removeListener?.(this._onSysTheme)
    this.stopPlayer()
  },
  methods: {
    api(path, opts = {}) {
      // 防连点：同一请求进行中重复触发直接复用同一个 Promise，不重复发请求。
      // 去重键带当前令牌（审查第3轮）：退出换账号后同名写请求不能复用
      // 旧账号在途请求，旧请求的 401 也不能把新账号踢下线。
      const method = (opts.method || 'GET').toUpperCase()
      const reqToken = this.token
      const key = reqToken + ' ' + method + ' ' + path + ' ' + (opts.body || '')
      this._inflight = this._inflight || {}
      // GET 不去重：复用在途旧快照会让刷新拿到删除/编辑前的状态；
      // 读请求靠 seq/串行链防旧响应覆盖。写请求去重防连点重复提交。
      if (method !== 'GET' && this._inflight[key]) return this._inflight[key]
      const { timeout = 30000, ...fetchOpts } = opts
      const promise = (async () => {
        // 超时/断网必须有中文提示且释放 loading；长操作由调用方放宽 timeout。
        // 超时覆盖读响应体全程（审查修复第3轮）：只罩 fetch 头部时，
        // 响应体卡死会让本页永远等下去、锁不释放、无法重试。
        // 非幂等请求不自动重试（取舍见下）：响应丢失时服务器可能已做，
        // 自动重发会重复加词/复制/计费；改由提示老师先刷新确认再操作。
        // 幂等键要后端落表+全接口改造，改动大且线上风险高，本轮不做。
        const ctrl = new AbortController()
        const timer = setTimeout(() => ctrl.abort(), timeout)
        const uncertain = method !== 'GET'
        try {
          const r = await fetch(path, { ...fetchOpts, signal: ctrl.signal, headers: {
            'Content-Type': 'application/json', Authorization: 'Bearer ' + reqToken,
            ...(opts.headers || {}) } })
          const data = await r.json().catch(e => {
            if (e?.name === 'AbortError') throw e
            return {} })
          if (!r.ok) {
            // 会话过期/被停用/改密踢下线：直接回登录页，不要留在空列表里
            // 反复报错让老师猜。登录/首次设置本身的 401 不走这里。
            if (r.status === 401 && this.user && this.token === reqToken
                && !path.startsWith('/api/login') && !path.startsWith('/api/setup')
                && !path.startsWith('/api/logout')) {
              this._clearSession()
              this.err = '登录已失效，请重新登录'
            }
            const httpErr = new Error(data.detail || ('请求失败 ' + r.status + '，请稍后重试'))
            httpErr._http = true
            throw httpErr
          }
          return data
        } catch (e) {
          if (e?._http) throw e
          if (e?.name === 'AbortError')
            throw new Error(uncertain
              ? '请求超时：操作可能已在服务器完成，请先刷新或回首页确认结果，不要直接再点一次，以免重复添加、复制或扣费'
              : '请求超时，请检查网络后重试')
          throw new Error(uncertain
            ? '网络连接失败：操作可能已在服务器完成，请先刷新或回首页确认结果，不要直接再点一次，以免重复添加、复制或扣费'
            : '网络连接失败，请检查网络后重试')
        } finally { clearTimeout(timer) }
      })()
      this._inflight[key] = promise
      const clear = () => { if (this._inflight[key] === promise) delete this._inflight[key] }
      promise.then(clear, clear)
      return promise
    },
    // 防连点锁：同一操作进行中重复点击直接忽略；异常也释放
    async lock(key, fn) {
      if (this.pending[key]) return
      this.pending[key] = true
      try { return await fn() } finally { this.pending[key] = false }
    },
    // 短编辑排队锁：连点/连改不能丢最后一次（如勾选后改读音、全选后全不选、
    // 连续上移），同一 key 的操作按点击顺序串行执行，fn 内读最新状态。
    lockQueue(key, fn) {
      this._queues = this._queues || {}
      const session = this._sessionSeq || 0
      // 排队中的操作跨会话作废（审查第3轮）：退出换账号后，
      // 旧账号排队的编辑不能拿新账号令牌执行
      const run = () => (session === (this._sessionSeq || 0) ? fn() : undefined)
      const prev = this._queues[key] || Promise.resolve()
      const next = prev.then(run, run)
      this._queues[key] = next
      return next
    },
    // 任务状态串行链：打开/刷新/改设置/改标题的响应按发出顺序落地，
    // 慢的旧响应不能盖掉新状态；refresh 也不能因「正在刷新」被丢弃
    // （删词后刷新被丢、已删词在界面复活）。
    enqueueTask(fn) {
      const session = this._sessionSeq || 0
      const run = () => (session === (this._sessionSeq || 0) ? fn() : undefined)
      const prev = this._taskChain || Promise.resolve()
      const next = prev.then(run, run)
      this._taskChain = next
      return next
    },
    // ---- 并发与竞态守卫（审查修复第3轮）----
    // 异步回调只能落回发起时那个任务且老师还在任务页；已回首页或
    // 打开别的任务时不许把人拽回去，也不许把旧任务状态写进新任务。
    isCurrentTask(tid) {
      return tid != null && this.view === 'task' && this.task?.id === tid
    },
    // 打开新任务/回首页统一清理任务内临时状态：读音框、筛选、手动
    // 加词框、顺序视图、展开行、清单/确认弹窗不能跨任务残留，
    // 旧读音框更不能在新任务里改上一条的词。
    resetTaskUiState() {
      this.readingPick = null; this.filter = 'all'; this.newWord = ''
      this.orderView = 'orig'; this.expandedWord = null
      this.showWordlist = false; this.showStaleFinishConfirm = false
      this.genMsg = ''
    },
    // ---- 状态同步（审查修复第2轮）----
    // 短编辑先本地置待重新拼接：勾选/改读音一发出就不能再显示旧
    // 「已生成」，估算请求失败/竞态也不能把完成弹窗绕过去。编辑
    // 失败或实际无变化时，失败刷新/估算回填会恢复服务器状态。
    markLocalStale(tid = null) {
      if (tid != null && this.task?.id !== tid) return  // 旧任务编辑不能污染新任务状态
      if (this.task && this.exportsList.length
          && this.task.status === 'exported') {
        this.task.status = 'draft'
        this.task.has_stale_export = true
      }
    },
    // 改词/单字重新生成响应带任务有效状态，以服务器为准立即落地
    syncTaskState(src, tid = null) {
      if (!this.task || !src || src.task_status === undefined) return false
      if (tid != null && this.task.id !== tid) return false
      this.task.status = src.task_status
      this.task.has_stale_export = !!src.has_stale_export
      return true
    },
    // 词语响应落地：任务状态字段不塞进词语对象，其余以服务器为准
    applyWordResponse(w, nw, tid = null) {
      const { task_status, has_stale_export, ...word } = nw || {}
      const cur = (tid == null || this.task?.id === tid)
        ? this.task?.words.find(x => x.id === w.id) : null
      Object.assign(cur || w, word)
      if (tid == null || this.task?.id === tid) {
        if (!this.syncTaskState(nw, tid)) this.markLocalStale(tid)  // 旧响应兜底
      }
      return cur || w
    },
    // 短编辑跟踪：步进/生成/拼接/完成前等编辑队列全部落库，
    // 不能编辑还没存就拿旧清单生成或绕过待重新拼接确认
    trackEdit(p) {
      this._editPromises = this._editPromises || new Set()
      this._editPromises.add(p)
      const done = () => this._editPromises.delete(p)
      p.then(done, done)
      return p
    },
    async awaitEdits() {
      while ((this._editPromises && this._editPromises.size)
          || this._settingsSavePromise) {
        const ps = [...(this._editPromises || [])]
        if (this._settingsSavePromise) ps.push(this._settingsSavePromise)
        await Promise.allSettled(ps)
      }
    },
    // 等编辑落库后再拉一次估算对账（顺序/重复/状态）；估算失败
    // 不回滚本地 stale，仍按待重新拼接处理，不误报已生成
    async settleEdits() {
      await this.awaitEdits()
      if (this.task) await this._refreshEstimate()
    },
    goStep(n) {
      this.stopPlayer(); this.readingPick = null; this.step = n
      if (n === 5) this.ensureTeachers()
      window.scrollTo(0, 0)
    },
    // 全局 loading 遮罩：耗时操作显示，拦截一切点击；延迟 250ms 显示防闪烁；
    // 计数嵌套（上传内含识别）；看门狗超时自动消失，异常路径 finally 保证释放
    beginLoading(text, delay = 250, watchdogMs = 240000) {
      this._loadingCount = (this._loadingCount || 0) + 1
      const token = {}
      this._loadingTokens = this._loadingTokens || new Set()
      this._loadingTokens.add(token)
      token.timer = setTimeout(() => { this.loadingText = text }, delay)
      // 看门狗须长于对应请求超时，否则遮罩先消失、用户误以为可操作
      token.watchdog = setTimeout(() => this.endLoading(token), watchdogMs)
      return token
    },
    endLoading(token) {
      if (!token || !this._loadingTokens?.has(token)) return
      this._loadingTokens.delete(token)
      clearTimeout(token.timer); clearTimeout(token.watchdog)
      this._loadingCount = Math.max(0, (this._loadingCount || 1) - 1)
      if (this._loadingCount === 0) this.loadingText = ''
    },
    async withLoading(text, fn, delay = 250, watchdogMs = 240000) {
      const token = this.beginLoading(text, delay, watchdogMs)
      try { return await fn() } finally { this.endLoading(token) }
    },
    flash(e) {
      const text = e?.message || String(e)
      this.err = text
      clearTimeout(this._errTimer)
      this._errTimer = setTimeout(() => { if (this.err === text) this.err = '' }, 8000)
    },
    // ---- 单播放器（iOS 出声修复）----
    unlockPlayer() {
      // 必须在点击手势内同步调用：先用同一 Audio 元素播一小段静音解锁，
      // 之后异步请求回来换 src 再 play，iOS Safari 才不拦截
      if (!this._player) {
        this._player = new Audio()
        this._player.setAttribute('playsinline', '')
        this._player.preload = 'auto'
        const el = this._player
        el.addEventListener('loadedmetadata', () => {
          if (this.nowPlaying) this.barDuration = isFinite(el.duration) ? el.duration : 0 })
        el.addEventListener('durationchange', () => {
          if (this.nowPlaying) this.barDuration = isFinite(el.duration) ? el.duration : 0 })
        el.addEventListener('timeupdate', () => {
          if (this.nowPlaying && !this.barSeeking) this.barTime = el.currentTime || 0 })
        el.addEventListener('play', () => { if (this.nowPlaying) this.barPlaying = true })
        el.addEventListener('pause', () => { if (this.nowPlaying) this.barPlaying = false })
        el.addEventListener('ended', () => {
          // 整段播完自动收起播放条；短试听不走 nowPlaying 不受影响
          if (this.nowPlaying) this.stopNowPlaying() })
        el.addEventListener('error', () => {
          if (this.nowPlaying && el.error && el.networkState === 3) {
            this.stopNowPlaying()
            this.flash(new Error('音频加载失败：文件可能已过期或网络不好，请重新拼接或检查网络后重试')) } })
      }
      if (!this._playerUnlocked) {
        try {
          this._player.muted = true
          this._player.src = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEARKwAAIhYAQACABAAZGF0YQAAAAA='
          const pr = this._player.play()
          if (pr) pr.then(() => {
            this._playerUnlocked = true
            if (!this._playSeq) { this._player.pause(); this._player.muted = false }
          }).catch(() => { this._player.muted = false })
        } catch (e) { /* 解锁失败不阻塞，后面有兜底按钮 */ }
      }
      return this._player
    },
    stopPlayer(stopFull = true) {
      // 全局单播放器互斥：逐词试听/音色试听与整段播放不能同时出声。
      // 切页/换任务也走这里：旧的「点这里播放」兜底一并清掉，
      // 不能在新页面播出上一页（甚至已删除）的音频。
      this.playFallback = null
      // 排队等播的音色/词语试听一并取消（审查第3轮）：老师已点别的
      // 播放/切页后，旧队列不能在后面突然出声盖掉最新操作
      this._nextVoice = null; this._nextPreview = null
      this._playSeq = (this._playSeq || 0) + 1
      if (this._player) { try { this._player.pause() } catch (e) {} }
      this.nowPlaying = null; this.barPlaying = false
      this.barTime = 0; this.barDuration = 0; this.barSeeking = false
      if (stopFull) this.stopFullPlayer()
      return this._playSeq
    },
    stopNowPlaying() {
      // 停止首页长按的整段播放并收起播放条
      this._playSeq = (this._playSeq || 0) + 1
      if (this._player) {
        try { this._player.pause(); this._player.currentTime = 0 } catch (e) {}
      }
      this.nowPlaying = null; this.barPlaying = false
      this.barTime = 0; this.barDuration = 0; this.barSeeking = false
    },
    stopFullPlayer(reset = false) {
      const el = this.$refs.fullPlayer
      if (el) {
        try { el.pause(); if (reset) el.currentTime = 0 } catch (e) {}
      }
      this.playerPlaying = false
      if (reset) this.playerTime = 0
    },
    async toggleBarPlay() {
      const bar = this.playBar
      if (!bar) return
      const el = this.unlockPlayer()
      if (this.barPlaying) { el.pause(); return }
      this.stopFullPlayer()  // 与详情整段互斥（同一时刻只播一段）
      try {
        if (this.barDuration && el.currentTime >= this.barDuration - 0.2) el.currentTime = 0
        el.muted = false
        await el.play()
      } catch (e) {
        this.barPlaying = false
        this.flash(new Error('播放没成功：请检查网络后重试；如果文件已过期，请重新拼接'))
      }
    },
    stopBar() {
      if (!this.playBar) return
      this.stopNowPlaying()
    },
    onBarSeekInput(ev) {
      this.barSeeking = true
      this.barTime = Number(ev.target.value) || 0
    },
    onBarSeekChange(ev) {
      if (this._player) this._player.currentTime = Number(ev.target.value) || 0
      this.barSeeking = false
    },
    fmtTime(sec) {
      if (!isFinite(sec) || sec < 0) sec = 0
      const m = Math.floor(sec / 60), ss = Math.floor(sec % 60)
      return m + ':' + String(ss).padStart(2, '0')
    },
    fmtMB(bytes) {
      if (!bytes) return '—'
      return bytes < 1024 * 1024
        ? Math.round(bytes / 1024) + 'KB'
        : (bytes / 1024 / 1024).toFixed(1) + 'MB'
    },
    bookText(b) {
      if (b.kind === 'word')
        return b.wrong === b.correct ? b.wrong + '（不自动纠正）'
          : b.wrong + ' → ' + b.correct
      let py = []
      try { py = JSON.parse(b.reading || '[]') } catch (e) {}
      return b.wrong + ' 读 ' + py.join(' ')
    },
    pickExport(e) {
      this.stopFullPlayer()
      this.playerExportId = e.id
      this.playerTime = 0; this.playerDuration = 0
    },
    async toggleFullPlay() {
      const el = this.$refs.fullPlayer
      if (!el || !this.selectedExport || this.selectedExport.missing) return
      if (this.playerPlaying) { el.pause(); return }
      this.stopPlayer(false)  // 先停逐词试听，再播整段（互斥）
      this.playFallback = null
      try {
        if (this.playerDuration && el.currentTime >= this.playerDuration - 0.2)
          el.currentTime = 0  // 播完再点播放，从头开始
        el.playbackRate = this.playerRate
        await el.play()  // 在点击手势内直接 play，iOS 才出声
      } catch (e) {
        this.playerPlaying = false
        this.flash(new Error('播放没成功：请检查网络后重试；如果文件已过期，请重新拼接'))
      }
    },
    onPlayerMeta() {
      const el = this.$refs.fullPlayer
      if (!el) return
      this.playerDuration = isFinite(el.duration) ? el.duration : 0
      this.playerTime = el.currentTime || 0
      el.playbackRate = this.playerRate
    },
    onPlayerTime() {
      const el = this.$refs.fullPlayer
      if (el && !this.playerSeeking) this.playerTime = el.currentTime || 0
    },
    onSeekInput(ev) {
      this.playerSeeking = true
      this.playerTime = Number(ev.target.value) || 0
    },
    onSeekChange(ev) {
      const el = this.$refs.fullPlayer
      // 拖动松手才跳：后端 Range 分段下载，不整文件重下
      if (el) el.currentTime = Number(ev.target.value) || 0
      this.playerSeeking = false
    },
    setPlayerRate(r) {
      this.playerRate = r
      const el = this.$refs.fullPlayer
      if (el) el.playbackRate = r
    },
    onPlayerEnded() {
      this.playerPlaying = false
      this.playerTime = this.playerDuration
    },
    onPlayerError() {
      const el = this.$refs.fullPlayer
      if (el && el.error && el.networkState === 3)
        this.flash(new Error('音频加载失败：文件可能已过期或网络不好，请重新拼接或检查网络后重试'))
    },
    async playUrl(url, label = '', full = null) {
      const seq = this.stopPlayer()
      const player = this.unlockPlayer()
      this.playFallback = null
      if (full) {
        // 整段播放：记状态显示底部播放条，关掉功能框也能暂停/停止/拖进度
        this.nowPlaying = full; this.barPlaying = false
        this.barTime = 0; this.barDuration = 0
      }
      try {
        player.muted = false
        player.src = url
        player.load()
        await player.play()
        if (seq !== this._playSeq) player.pause()  // 已被更新的试听取代
      } catch (e) {
        if (seq === this._playSeq) {
          if (full) this.stopNowPlaying()
          this.playFallback = { url, label, full }
          this.flash(new Error('声音没自动播出来，请点页面上的播放按钮'))
        }
      }
    },
    async playFallbackNow() {
      if (!this.playFallback) return
      const { url, label, full } = this.playFallback
      this.playFallback = null
      await this.playUrl(url, label, full)
    },
    showMsg(text, ms = 4000) {
      this.msg = text
      clearTimeout(this._msgTimer)
      if (ms > 0) this._msgTimer = setTimeout(() => { if (this.msg === text) this.msg = '' }, ms)
    },
    login() { return this.lock('login', async () => {
      try {
        const d = await this.api('/api/login', { method: 'POST', body: JSON.stringify(this.loginForm) })
        this._sessionSeq = (this._sessionSeq || 0) + 1
        this.token = d.token; this.user = d.user
        localStorage.setItem('token', d.token); localStorage.setItem('user', JSON.stringify(d.user))
        this.msg = ''; this.err = ''
        if (d.user.role === 'admin') { this.view = 'admin'; this.loadAdmin() }
        else {
          this.view = 'home'; this.loadTasks()
        }
      } catch (e) { this.flash(e) }
    }) },
    doSetup() { return this.lock('setup', async () => {
      if (!this.setupForm.username.trim()) return this.flash(new Error('请填管理员用户名'))
      if (this.setupForm.password.length < 8) return this.flash(new Error('密码至少 8 位'))
      if (this.setupForm.password !== this.setupForm.password2) return this.flash(new Error('两次密码不一致'))
      this.busyCount++
      try {
        const d = await this.api('/api/setup', { method: 'POST', body: JSON.stringify({
          username: this.setupForm.username.trim(), password: this.setupForm.password,
          setup_token: this.setupForm.setup_token.trim() }) })
        this._sessionSeq = (this._sessionSeq || 0) + 1
        this.token = d.token; this.user = d.user; this.needSetup = false
        localStorage.setItem('token', d.token); localStorage.setItem('user', JSON.stringify(d.user))
        this.setupForm = { username: '', password: '', password2: '', setup_token: '' }
        this.view = 'admin'; this.loadAdmin()
        this.showMsg('管理员已创建，请先在下面填写 MiniMax 密钥，再创建老师账号', 8000)
      } catch (e) { this.flash(e) } finally { this.busyCount = Math.max(0, this.busyCount - 1) }
    }) },
    _clearSession() {
      this.stopPlayer()
      // 在途请求响应回来不能把已退出账号的任务/列表重新塞回界面
      this._sessionSeq = (this._sessionSeq || 0) + 1
      this._openSeq = (this._openSeq || 0) + 1
      this._loadSeq = (this._loadSeq || 0) + 1
      this._estSeq = (this._estSeq || 0) + 1
      this._wordbookSeq = (this._wordbookSeq || 0) + 1
      this.user = null; this.token = ''; this.task = null; this.view = 'home'
      this.tasks = []; this.wordbook = []; this.adminUsers = []; this.adminUsage = null
      this.tasksLoaded = false; this.wordbookLoaded = false; this.adminLoaded = false
      this.voicesReady = false; this.teachersReady = false; this.sheetLoadErr = false
      this.setupChecked = true; this.needSetup = false  // 已有账号退出后直接回登录，不卡在「正在打开」
      this.voices = []; this.teachers = []; this.minimaxKey = null; this.voicesCache = null
      this.undoStack = []; this.dupKeepSigs = {}; this._settingsBaseline = null
      this.adminLogs = []; this.logToken = ''; this.msg = ''; this.err = ''
      this.showPw = false; this.pwErr = ''; this.pwForm = { old: '', new: '', new2: '' }
      this.showWordlist = false; this.showStaleFinishConfirm = false
      // 长按功能框/读音选择也不能留在登录页上（标题、下载链接都是旧账号的）
      this.sheetTask = null; this.sheetDetail = null
      this.resetTaskUiState(); this.openingTaskId = null
      this._sheetSeq = (this._sheetSeq || 0) + 1
      this.exportsList = []; this.playerExportId = null
      this.playerTime = 0; this.playerDuration = 0; this.uploadProgress = ''
      this._voicesLoaded = false; this._teachersLoaded = false
      this._nextVoice = null; this._nextPreview = null
      // _previewBusy 不在这里重置：旧试听还在途时换账号点了新试听，
      // 重置会让两份重新生成并发打架；旧试听 finally 自会释放
      localStorage.removeItem('token'); localStorage.removeItem('user')
      this.showTheme = false
    },
    logout() { return this.lock('logout', async () => {
      await this.api('/api/logout', { method: 'POST' }).catch(() => {})
      this._clearSession()
    }) },
    setThemeMode(mode) {
      if (!THEME_MODES.includes(mode)) return
      this.themeMode = mode
      try { localStorage.setItem(THEME_KEY, mode) } catch (e) {}
      applyThemeAttrs(mode, this.accent)
    },
    setAccent(accent) {
      if (!ACCENTS.includes(accent)) return
      this.accent = accent
      try { localStorage.setItem(ACCENT_KEY, accent) } catch (e) {}
      applyThemeAttrs(this.themeMode, accent)
    },
    openPw() {
      this.pwForm = { old: '', new: '', new2: '' }; this.pwErr = ''; this.showPw = true
    },
    closePw() {
      if (this.pending.changePw) return
      this.showPw = false; this.pwForm = { old: '', new: '', new2: '' }; this.pwErr = ''
    },
    changePassword() { return this.lock('changePw', async () => {
      const session = this._sessionSeq || 0
      const f = this.pwForm
      if (!f.old) return this.pwErr = '请填当前密码'
      if (f.new.length < 6) return this.pwErr = '新密码至少 6 位'
      if (f.new.length > 128) return this.pwErr = '新密码太长了（最多 128 位）'
      if (f.new === f.old) return this.pwErr = '新密码不能和原密码相同'
      if (f.new !== f.new2) return this.pwErr = '两次新密码不一致'
      this.pwErr = ''
      try {
        await this.api('/api/me/password', { method: 'POST', body: JSON.stringify({
          old_password: f.old, new_password: f.new }) })
        if (session !== (this._sessionSeq || 0)) return  // 已换账号，不动新会话界面
        this.showPw = false; this.pwForm = { old: '', new: '', new2: '' }
        this.showMsg('密码已修改，其他设备需用新密码重新登录')
      } catch (e) {
        if (session === (this._sessionSeq || 0))
          this.pwErr = e?.message || '修改失败，请稍后重试'
      }
    }) },
    goNav(view) {
      // 顶部导航切换统一作废在途打开并清理任务内临时状态，
      // 异步结果不能把老师从新页面拽回旧任务
      this.stopPlayer(); this.msg = ''
      this._openSeq = (this._openSeq || 0) + 1
      this.openingTaskId = null; this.resetTaskUiState(); this.closeSheet()
      this.view = view
      if (view === 'home') this.loadTasks()
      else if (view === 'wordbook') this.loadWordbook()
      else if (view === 'admin') this.loadAdmin()
    },
    onSearch() {
      clearTimeout(this._searchTimer)
      this._searchTimer = setTimeout(() => this.loadTasks(false), 300)
    },
    async loadTasks(withUsage = true) {
      const seq = (this._loadSeq = (this._loadSeq || 0) + 1)
      try {
        // 列表与用量并行；搜索打字时不重复拉用量，省请求
        const [tasks, usage] = await Promise.all([
          this.api('/api/tasks?q=' + encodeURIComponent(this.search)),
          withUsage ? this.api('/api/usage').catch(() => null)
            : Promise.resolve(null),
        ])
        if (seq !== this._loadSeq) return  // 旧请求后回来不能盖掉新搜索结果
        this.tasks = tasks; this.tasksLoaded = true; this.tasksHasMore = tasks.length >= 200
        if (usage) this.usage = usage
      } catch (e) { if (seq === this._loadSeq) { this.tasksLoaded = true; this.flash(e) } }
    },
    async loadMoreTasks() {
      // 分页加载更早听写（后端 limit/offset，默认口径不变）
      if (this.pending.loadMore) return
      this.pending.loadMore = true
      const seq = this._loadSeq, offset = this.tasks.length
      try {
        const more = await this.api('/api/tasks?q=' + encodeURIComponent(this.search)
          + '&limit=200&offset=' + offset)
        if (seq !== this._loadSeq) return  // 期间已重新搜索/刷新，旧分页作废
        const seen = new Set(this.tasks.map(t => t.id))
        this.tasks = this.tasks.concat(more.filter(t => !seen.has(t.id)))
        this.tasksHasMore = more.length >= 200
      } catch (e) { this.flash(e) } finally { this.pending.loadMore = false }
    },
    // 音色/老师名单只在真正用到时拉一次（第1步/第5步分享），首页不预拉
    ensureVoices() {
      if (this._voicesLoaded) return
      this._voicesLoaded = true
      const session = this._sessionSeq || 0
      this.api('/api/voices').then(v => {
        if (session === (this._sessionSeq || 0)) { this.voices = v; this.voicesReady = true } })
        .catch(() => { if (session === (this._sessionSeq || 0)) {
          this._voicesLoaded = false; this.voicesReady = true } })
    },
    ensureTeachers() {
      if (this._teachersLoaded) return
      this._teachersLoaded = true
      const session = this._sessionSeq || 0
      this.api('/api/teachers').then(v => {
        if (session === (this._sessionSeq || 0)) { this.teachers = v; this.teachersReady = true } })
        .catch(() => { if (session === (this._sessionSeq || 0)) {
          this._teachersLoaded = false; this.teachersReady = true } })
    },
    newTask() { return this.lock('newTask', async () => {
      const d = new Date()
      const pad = n => String(n).padStart(2, '0')
      let base = `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}听写`
      const titles = new Set((this.tasks || []).map(t => t.title))
      let def = base, i = 2
      while (titles.has(def)) def = `${base}-${i++}`
      const title = prompt('听写标题（可改，如：第12课听写）', def)
      if (title === null) return
      try {
        const t = await this.api('/api/tasks', { method: 'POST', body: JSON.stringify({ title }) })
        // 创建途中老师已打开别的听写或长按功能框：不拽人，新听写在首页列表里
        if (this.view === 'home' && !this.openingTaskId && !this.sheetTask)
          await this.openTask(t.id)
        else this.showMsg('已新建听写，回首页可看到')
      } catch (e) { this.flash(e) }
    }) },
    // 长按列表项弹功能框：500ms 触发，移动超 10px（滚动）取消，
    // 长按松手后的 click 被吞掉，不误触进任务；触摸与鼠标都走 pointer 事件
    lpStart(t, e) {
      if (e.button !== undefined && e.button !== 0) return  // 右键/中键不算长按
      if (this.openingTaskId || this.sheetTask) return  // 打开中/功能框已开，不叠加
      this.lpEnd()
      this._lpX = e.clientX; this._lpY = e.clientY
      this._lpTimer = setTimeout(() => {
        this._lpTimer = null; this._lpSuppress = true
        try { navigator.vibrate?.(30) } catch (err) {}
        this.openSheet(t)
      }, 500)
    },
    lpMove(e) {
      if (this._lpTimer && (Math.abs(e.clientX - this._lpX) > 10
          || Math.abs(e.clientY - this._lpY) > 10)) this.lpEnd()
    },
    lpEnd() {
      if (this._lpTimer) { clearTimeout(this._lpTimer); this._lpTimer = null }
      if (this._lpSuppress) {
        // 长按松手后的 click 紧随 pointerup；若 click 被遮罩吃掉没落到卡片上
        // （鼠标无隐式指针捕获），抑制标记不能留着吞掉下一次正常点击。
        const token = (this._lpSuppressToken = (this._lpSuppressToken || 0) + 1)
        setTimeout(() => {
          if (this._lpSuppressToken === token) this._lpSuppress = false
        }, 400)
      }
    },
    lpClick(t) {
      if (this._lpSuppress) { this._lpSuppress = false; return }
      // 任务卡防连点（审查修复第3轮）：打开中连点/点别的卡都不再排队
      // 串行打开，卡片上显示「打开中…」给加载反馈
      if (this.openingTaskId || this.sheetTask) return
      this.openTask(t.id)
    },
    async openSheet(t) {
      if (this.view !== 'home' || this.openingTaskId) return
      this._openSeq = (this._openSeq || 0) + 1  // 取消在途打开，功能框不叠到任务页
      const seq = (this._sheetSeq = (this._sheetSeq || 0) + 1)
      this.sheetTask = t; this.sheetDetail = null; this.sheetLoadErr = false
      if (t.mine) this.ensureTeachers()
      try {
        const d = await this.api('/api/tasks/' + t.id)
        // 关掉又重开同一条时，旧请求后回来不能盖掉新详情
        if (seq === this._sheetSeq && this.sheetTask?.id === t.id)
          this.sheetDetail = d
      } catch (e) { if (seq === this._sheetSeq) { this.sheetLoadErr = true; this.flash(e) } }
    },
    closeSheet() {
      this._sheetSeq = (this._sheetSeq || 0) + 1
      this.sheetTask = null; this.sheetDetail = null; this.sheetLoadErr = false
    },
    sheetPlay(e) {
      if (this.view !== 'home' || !this.sheetTask || !this.sheetDetail) return
      this.unlockPlayer()  // 手势内解锁，iOS 才出声
      const title = this.sheetTask.title
        + (this.sheetDetail.exports.length > 1 ? ' · 第' + e.segment_no + '段' : '')
      const full = { taskId: this.sheetTask.id, exportId: e.id, title }
      this.closeSheet()  // 关功能框，底部播放条接管暂停/停止/进度
      this.playUrl(this.exportPlayUrl(e), title, full)
    },
    sheetCopy() { return this.lock('sheetCopy', async () => {
      const srcId = this.sheetTask.id
      const session = this._sessionSeq || 0
      try {
        const t = await this.api(`/api/tasks/${srcId}/copy`, { method: 'POST' })
        if (session !== (this._sessionSeq || 0)) return
        if (this.sheetTask?.id === srcId) this.closeSheet()
        // 复制途中老师已关掉功能框进别的页面，不能把人拽到副本里
        if (this.view === 'home' && !this.openingTaskId && !this.sheetTask)
          await this.openTask(t.id)
        else this.showMsg('已复制一份，回首页可看到')
      } catch (e) { this.flash(e) }
    }) },
    sheetDelete() { return this.lock('sheetDelete', async () => {
      const delId = this.sheetTask.id
      const session = this._sessionSeq || 0
      if (!confirm(`删除「${this.sheetTask.title}」？删除后不能恢复。`)) return
      try {
        await this.api('/api/tasks/' + delId, { method: 'DELETE' })
        if (session !== (this._sessionSeq || 0)) return
        if (this.nowPlaying?.taskId === delId) this.stopNowPlaying()
        if (this.playFallback?.full?.taskId === delId) this.playFallback = null
        if (this.sheetTask?.id === delId) this.closeSheet()
        this.showMsg('已删除')
        if (this.openingTaskId === delId) {
          this._openSeq = (this._openSeq || 0) + 1; this.openingTaskId = null
        }
        if (this.task?.id === delId && this.view === 'task') {
          // 长按删掉的正是当前编辑的任务：回首页，不留在已删任务编辑页
          this.stopPlayer(); this._openSeq = (this._openSeq || 0) + 1
          this.task = null; this.exportsList = []; this.resetTaskUiState()
          this.view = 'home'
        }
        if (this.view === 'home') await this.loadTasks(false)
      } catch (e) { this.flash(e) }
    }) },
    // 功能框内的保存串行排队：连勾两位老师/连改分享范围不能互相覆盖，
    // 响应也只能落回当时那条听写的功能框（关掉或换了一条就丢弃）。
    sheetPatch(patch) {
      const id = this.sheetTask?.id
      if (!id) return Promise.resolve()
      this._sheetPatchCount = (this._sheetPatchCount || 0) + 1
      this.pending.sheetPatch = true
      return this.lockQueue('sheetPatch', () => this._sheetPatch(id, patch))
        .finally(() => {
          if (--this._sheetPatchCount <= 0) this.pending.sheetPatch = false
        })
    },
    async _sheetPatch(id, patch) {
      try {
        const d = await this.api('/api/tasks/' + id,
          { method: 'PATCH', body: JSON.stringify(patch) })
        if (this.sheetTask?.id === id) {
          this.sheetDetail = d; this.sheetTask.title = d.title
        }
        this.loadTasks(false)
      } catch (e) {
        this.flash(e)
        // 还有排队的保存时不重载：重载的旧快照可能后回来盖掉排队
        // 保存的结果；最后一份失败时自然会走到这里重载对齐
        if (this.sheetTask?.id === id && (this._sheetPatchCount || 0) <= 1)
          this.openSheet(this.sheetTask)
      }
    },
    sheetToggleShare(uid, on) {
      const id = this.sheetTask?.id
      if (!id) return
      // 增量增删（审查第3轮）：整表覆盖会丢另一台设备刚勾的老师；
      // 关掉功能框后排队中的勾选也要生效，不能静默丢弃
      return this.sheetPatch(on ? { shared_add: [uid] } : { shared_remove: [uid] })
    },
    renameTask(t) { return this.lock('rename' + t.id, async () => {
      const session = this._sessionSeq || 0
      const title = prompt('听写标题', t.title)
      if (title === null) return
      if (!title.trim()) return this.flash(new Error('标题不能为空'))
      if (title.trim() === t.title) return
      try {
        await this.api('/api/tasks/' + t.id,
          { method: 'PATCH', body: JSON.stringify({ title: title.trim() }) })
        if (session !== (this._sessionSeq || 0)) return
        if (this.sheetTask?.id === t.id) this.closeSheet()
        this.showMsg('已改名为「' + title.trim() + '」')
        await this.loadTasks(false)
      } catch (e) { this.flash(e) }
    }) },
    openTask(id, keepStep = false) {
      this.stopPlayer()  // 换任务/刷新状态前先停声，不串到新任务
      this.ensureVoices()
      const seq = (this._openSeq = (this._openSeq || 0) + 1)
      this._estSeq = (this._estSeq || 0) + 1  // 旧估算响应不能盖新任务状态
      if (!keepStep) this.openingTaskId = id  // 卡片「打开中…」加载反馈
      const done = () => {
        if (!keepStep && this.openingTaskId === id) this.openingTaskId = null }
      return this.enqueueTask(async () => {
      try {
        const task = await this.api('/api/tasks/' + id)
        if (seq !== this._openSeq) return  // 旧请求后回来不能盖掉新打开的听写
        // 刷新（keepStep）只能落回仍在看的那个任务：老师已回首页或
        // 打开别的任务时，异步刷新不能把人拽回旧任务（审查修复第3轮）
        if (keepStep && !this.isCurrentTask(id)) return
        if (!keepStep || this.task?.id !== id) {
          this.undoStack = []  // 撤销栈不能跨任务
          this.resetTaskUiState()  // 读音框/筛选/加词框等不能跨任务残留
          this.closeSheet()  // 功能框不能叠到已打开的任务上
        }
        this.task = task
        this._settingsBaseline = { ...task.settings }
        this._titleDirty = false
        this.exportsList = this.task.exports || []
        this.view = 'task'; this.genMsg = ''
        if (!keepStep) {
          // 落点：已导出→5；待重新拼接且词都生成好（只差拼接）→5，
          // 不能落第 4 步让老师误点重新生成耗额度；还有未生成词→4
          // 先生成；有词→3；有照片无词→2；新任务→1（审查修复第2轮）
          const sel = this.task.words.filter(w => w.selected)
          const allDone = sel.length > 0 && sel.every(w => w.status === 'done')
          const generated = this.task.words.some(w => w.status !== 'pending' || w.clip_key)
          this.step = this.task.status === 'exported' ? 5
            : this.task.has_stale_export && allDone ? 5
            : generated ? 4
            : this.task.words.length ? 3
            : this.task.photos.length ? 2 : 1
        }
        if (this.step === 5) this.ensureTeachers()
        if (!keepStep) window.scrollTo(0, 0)
      } catch (e) { if (seq === this._openSeq) this.flash(e) }
      finally { done() }
      })
    },
    // 只刷新发起时那个任务且老师还在任务页；已回首页/换任务直接跳过，
    // 列表由回首页的 loadTasks 对账，不把人拽回去（审查修复第3轮）
    async refresh(tid = this.task?.id) {
      if (this.isCurrentTask(tid)) await this.openTask(tid, true)
    },
    stepDone(n) {
      // 仅作状态展示，步骤条不可点击
      if (!this.task) return false
      if (n === 1) return this.step > 1
      if (n === 2) return this.task.photos.length > 0 || this.task.words.length > 0
      if (n === 3) return this.selectedWords.length > 0
      if (n === 4) return this.dictWords.length > 0 &&
        this.dictWords.every(w => w.status === 'done')
      return this.task.status === 'exported' && this.exportsList.some(e => !e.missing)
    },
    async prevStep() {
      if (this.busy || this.pending.stepNav || this.step <= 1) return
      const tid = this.task?.id, fromStep = this.step
      this.pending.stepNav = true
      try {
        await this.settleEdits()  // 短编辑未落库不能步进（审查修复第2轮）
        if (!this.isCurrentTask(tid) || this.step !== fromStep) return
        if (this.step > 1) this.goStep(this.step - 1)
      } finally { this.pending.stepNav = false }
    },
    async nextStep() {
      if (this.busy || this.pending.stepNav) return
      const tid = this.task?.id, fromStep = this.step
      this.pending.stepNav = true
      try {
      await this.settleEdits()  // 先等勾选/改读音/设置落库再按最新状态判断
      if (!this.isCurrentTask(tid) || this.step !== fromStep) return
      if (this.step === 2 && !this.task.photos.length && !this.task.words.length) {
        if (!confirm('还没上传照片。可以继续，下一步手动加词；也可以先拍照上传。继续到下一步？')) return
      }
      if (this.step === 2 && this.task.photos.some(p => p.status === 'pending' || p.status === 'recognizing')) {
        if (!confirm('有照片还没识别完，清单里可能缺词。继续到下一步？')) return
      }
      if (this.step === 3 && !this.selectedWords.length) {
        if (!confirm('还没有选中词语，生成时需要至少勾选一个词。继续到下一步？')) return
      }
      if (this.step === 3 && this.showDupAlert) {
        if (!confirm('还有重复词语没处理，听写时会重复读。确定继续？')) return
      }
      if (this.step === 3) {
        const suspects = this.selectedWords.filter(w => w.suspect)
        if (suspects.length && !confirm(
          `有 ${suspects.length} 个疑似错词（${suspects.slice(0, 5).map(w => w.text).join('、')}），` +
          '确认没问题再继续？')) return
      }
      if (this.step === 4) {
        const notDone = this.dictWords.filter(w => w.status !== 'done').length
        if (notDone && !confirm(`还有 ${notDone} 个词未生成成功，拼接时会提示先生成。继续到下一步？`)) return
      }
      if (this.step < 5) this.goStep(this.step + 1)
      } finally { this.pending.stepNav = false }
    },
    finishTask() {
      this.stopPlayer(); this.resetTaskUiState(); this.openingTaskId = null
      this._openSeq = (this._openSeq || 0) + 1; this.view = 'home'; this.loadTasks()
    },
    async finishFromStep5() {
      if (this.pending.stepNav) return
      const tid = this.task?.id
      this.pending.stepNav = true
      try {
        // 先等短编辑落库并对账状态：勾选/改读音刚发出就点完成，
        // 不能靠竞态绕过待重新拼接确认（审查修复第2轮）
        await this.settleEdits()
      } finally { this.pending.stepNav = false }
      if (!this.isCurrentTask(tid)) return  // 等待期间已返回/换任务，不再弹确认
      // 自己的听写还有旧导出待更新时必须确认；共享只读不能在原件重拼，
      // 不弹一个点了也做不了的「现在重新拼接」。
      if (this.task?.mine && this.hasStaleExport) {
        this.showStaleFinishConfirm = true
        return
      }
      this.finishTask()
    },
    confirmStaleReexport() {
      this.showStaleFinishConfirm = false
      this.exportAudio()
    },
    confirmStaleFinishHome() {
      this.showStaleFinishConfirm = false
      this.finishTask()
    },
    regenWord(w) {
      this.unlockPlayer()
      const tid = this.task?.id
      const seq = this.stopPlayer()
      return this.lock('regen' + w.id, () => this.withLoading('重新生成中，请稍等…', async () => {
        try {
          const nw = await this.api(`/api/words/${w.id}/regenerate`, { method: 'POST', timeout: 210000 })
          // 同步任务状态：后端已回草稿，前端不能继续显示已生成、
          // 第 5 步不提示、点完成不弹窗（审查修复第2轮）
          const cur = this.applyWordResponse(w, nw, tid)
          if (nw.warn) this.flash(new Error(nw.warn)); else this.showMsg('已重新生成：' + cur.text)
          // 重新生成途中老师已点别的试听/切页：不能再出声盖掉最新操作
          if (seq === this._playSeq)
            await this.playUrl('/api/clips/' + cur.clip_key + '?token=' + this.token, cur.text)
        } catch (e) {
          // 超时时服务器可能已生成并回草稿：先按待重新拼接处理，
          // 估算对账确认没变会恢复已生成，不能留假已生成
          if (w.selected && this.task?.id === tid) {
            this.markLocalStale(tid); this.refreshEstimate() }
          if (seq === this._playSeq) this.flash(e)
        }
      }))
    },
    snapshot() { this.undoStack.push(JSON.stringify(this.task.words)); if (this.undoStack.length > 20) this.undoStack.shift() },
    undo() { return this.lock('undo', () => this.withLoading('撤销中，请稍等…', async () => {
      // 先不弹栈：撤销中途失败（另一台设备在生成/已删词）保留快照可重试，
      // 不能静默半撤销还把撤销机会弄丢；遮罩防本机撤销途中再编辑。
      const tid = this.task?.id, taskAtStart = this.task
      const prev = this.undoStack[this.undoStack.length - 1]; if (!prev) return
      const prevWords = JSON.parse(prev)
      const prevIds = new Set(prevWords.map(w => w.id))
      let failed = 0
      // 撤销加词/拆分：删掉快照之后多出来的词
      for (const cur of [...taskAtStart.words])
        if (!prevIds.has(cur.id))
          await this.api('/api/words/' + cur.id, { method: 'DELETE' })
            .catch(() => { failed++ })
      // 恢复被删词（原位置/勾选/读音）、改回文本/勾选/读音
      let lastId = null
      for (const pw of prevWords) {
        const cur = taskAtStart.words.find(w => w.id === pw.id)
        if (!cur) {
          const d = await this.api(`/api/tasks/${tid}/words`, { method: 'POST',
            body: JSON.stringify({ text: pw.text, after_id: lastId ?? 0,
              selected: pw.selected, pinyin: pw.pinyin,
              repeat_override: pw.repeat_override, pause_override: pw.pause_override,
              sort_dict: pw.sort_dict, photo_id: pw.photo_id,
              auto_corrected: !!pw.auto_corrected, original_text: pw.original_text,
              clip_key: pw.clip_key }) }).catch(() => { failed++; return null })
          if (d) lastId = d.id
        } else {
          lastId = pw.id
          const patch = {}
          if (cur.text !== pw.text) patch.text = pw.text
          if (cur.selected !== pw.selected) patch.selected = pw.selected
          // 文本与读音一起恢复：只改文本时后端会按自动拼音重算，
          // 老师改过的多音字读音会在撤销时被悄悄丢掉
          if (JSON.stringify(cur.pinyin) !== JSON.stringify(pw.pinyin))
            patch.pinyin = pw.pinyin
          if ((cur.repeat_override ?? null) !== (pw.repeat_override ?? null))
            patch.repeat_override = pw.repeat_override ?? 0
          if ((cur.pause_override ?? null) !== (pw.pause_override ?? null))
            patch.pause_override = pw.pause_override ?? -1
          // 撤销是恢复旧值，不能把「新值->旧值」反向记进词语库纠正链，
          // 否则之后识别到旧错词不再自动纠正。
          if (Object.keys(patch).length) patch.skip_wordbook = true
          if (Object.keys(patch).length)
            await this.api('/api/words/' + pw.id, { method: 'PATCH',
              body: JSON.stringify(patch) }).catch(() => { failed++ })
        }
      }
      await this.refresh(tid)
      if (failed) this.flash(new Error(
        `撤销有 ${failed} 步没成功（可能另一台设备正在生成或词语已变化），已保留撤销记录，可稍后再点撤销`))
      else if (this.task?.id === tid) this.undoStack.pop()  // 不弹新任务的撤销栈
    })) },
    patchTask(patch, tidOverride = null) {
      const tid = tidOverride ?? this.task.id
      const session = this._sessionSeq || 0
      this._estSeq = (this._estSeq || 0) + 1
      return this.enqueueTask(async () => {
        const local = this.task
        try {
          const fresh = await this.api('/api/tasks/' + tid,
            { method: 'PATCH', body: JSON.stringify(patch) })
          if (session !== (this._sessionSeq || 0) || this.task?.id !== tid) return true
          // 以服务器为准（审查修复第2轮）：本次没改的字段也用响应值，
          // 本地旧值盖回去会把另一台设备刚改的分享范围/名单/设置
          // 显示成旧的，误导老师。只保留尚未发出的本地编辑：
          // 正在输入的标题、保存途中又改的设置字段（dirty 循环会再存）。
          const prevBaseline = this._settingsBaseline || {}
          if (patch.settings) this._settingsBaseline = { ...fresh.settings }
          if (patch.title !== undefined) {
            if (local.title === patch.title) this._titleDirty = false
            else fresh.title = local.title  // 保存途中又改了标题，保留待存新值
          } else if (this._titleDirty) fresh.title = local.title
          this.task = fresh
          this.exportsList = this.task.exports || []
          if (this._settingsDirty) {
            const unsaved = {}
            for (const k of Object.keys(local.settings || {}))
              if (local.settings[k] !== prevBaseline[k]
                  && local.settings[k] !== fresh.settings[k])
                unsaved[k] = local.settings[k]
            this.task.settings = { ...this.task.settings, ...unsaved }
          }
          return true
        } catch (e) {
          this.flash(e)
          if (patch.settings && this.task?.id === tid) {
            // 保存失败（如另一台设备正在生成被 409）：界面设置退回服务器基线，
            // 不能显示已改、实际按旧设置生成。保存途中又改的字段保留待下次保存。
            const base = this._settingsBaseline || {}
            for (const k of Object.keys(patch.settings))
              if (this.task.settings[k] === patch.settings[k] && base[k] !== undefined)
                this.task.settings[k] = base[k]
          } else if (this.task?.id === tid) {
            // 标题/可见范围/分享保存失败：刷新与服务器对齐（排队，不等自己）
            if (patch.title !== undefined) this._titleDirty = false
            this.refresh(tid).catch(() => {})
          }
          return false
        }
      })
    },
    saveSettings() {
      // 只发与服务器基线相比改动的字段：另一台设备/标签改的其他字段不被整包覆盖。
      // 连改多个设置时不丢最后一次：进行中只标记待保存，完成后按新基线再算 diff。
      const tid = this.task?.id
      if (this._savingSettings) {
        if (this._savingSettingsTid === tid) {
          this._settingsDirty = true; return this._settingsSavePromise }
        // 旧任务保存还在途：新任务保存排队等它结束再跑，不能共用
        // 同一条 diff 循环把两个任务的设置串在一起
        const queued = (this._settingsSavePromise || Promise.resolve())
          .then(() => { if (this.task?.id === tid) return this.saveSettings() })
        this._settingsSavePromise = queued
        return queued
      }
      const session = this._sessionSeq || 0
      this._savingSettings = true; this._savingSettingsTid = tid
      const run = (async () => {
        let failures = 0
        try {
          do {
            if (session !== (this._sessionSeq || 0)) break  // 已换账号，旧保存循环作废
            if (this.task?.id !== tid) break  // 已换任务，旧循环不碰新任务设置
            this._settingsDirty = false
            const base = this._settingsBaseline || {}
            const diff = {}
            for (const k of Object.keys(this.task.settings))
              if (this.task.settings[k] !== base[k]) diff[k] = this.task.settings[k]
            if (!Object.keys(diff).length) break
            this.markLocalStale(tid)  // 保存落地前先按待重新拼接，响应会按服务器状态纠正
            const ok = await this.patchTask({ settings: diff }, tid)
            if (ok) { failures = 0; continue }
            // 保存失败（审查修复第2轮）：patchTask 已把没再改的字段
            // 退回基线；保存途中又改的字段还留着界面新值，必须自动
            // 带最新值重试，不能等下次改设置才存、界面与服务器长期
            // 不一致。重试仍失败就把剩余字段也退回基线并明确提示。
            failures++
            if (this.task?.id !== tid) break
            const curBase = this._settingsBaseline || {}
            const remaining = Object.keys(this.task.settings)
              .filter(k => this.task.settings[k] !== curBase[k])
            if (remaining.length && failures < 3) {
              this._settingsDirty = true
              continue
            }
            if (remaining.length) {
              for (const k of remaining)
                if (curBase[k] !== undefined) this.task.settings[k] = curBase[k]
              this.flash(new Error('设置保存失败，界面已退回服务器上的设置，请稍后再改'))
            }
            break
          } while (this._settingsDirty)
        } finally {
          this._savingSettings = false; this._savingSettingsTid = null
          if (this._settingsSavePromise === run) this._settingsSavePromise = null
        }
      })()
      this._settingsSavePromise = run
      return run
    },
    copyTask() { return this.lock('copyTask', async () => {
      const srcId = this.task.id
      try {
        const t = await this.api(`/api/tasks/${srcId}/copy`, { method: 'POST' })
        // 复制途中老师已回首页或打开别的任务：不拽到副本里
        if (this.isCurrentTask(srcId)) await this.openTask(t.id)
        else this.showMsg('已复制一份，回首页可看到')
      } catch (e) { this.flash(e) }
    }) },
    delTask() { return this.lock('delTask', async () => {
      const delId = this.task.id
      if (!confirm('删除这次听写？删除后不能恢复。')) return
      try {
        await this.api('/api/tasks/' + delId, { method: 'DELETE' })
        if (this.nowPlaying?.taskId === delId) this.stopNowPlaying()
        if (this.task?.id === delId) {
          this.stopPlayer(); this._openSeq = (this._openSeq || 0) + 1
          this.task = null; this.exportsList = []; this.resetTaskUiState()
          this.view = 'home'; this.loadTasks()
        } else if (this.view === 'home') this.loadTasks(false)
        // 已在看别的任务时不拽人，删除结果回首页列表可见
      } catch (e) { this.flash(e) }
    }) },
    photoUrl(p) {
      // 列表用 480px 缩略图，点「看大图」才下载 1600px 原图，省带宽
      return '/api/photos/' + p.id + '/file?thumb=1&token=' + this.token
    },
    viewPhoto(p) {
      window.open('/api/photos/' + p.id + '/file?token=' + this.token, '_blank')
    },
    photoStatus(p) {
      return { pending: '待识别', recognizing: '识别中…', done: `已识别 ${p.word_count} 词`, failed: '识别失败，可重试',
               quota: '额度用完，稍后重试', expired: '已过期清理' }[p.status] || '状态未知'
    },
    setUploadProgress(text) {
      this.uploadProgress = text
      if (this.loadingText) this.loadingText = text
    },
    // 解析 JPEG 头里的 EXIF 方向与原始尺寸（只读文件头，不解码整图）。
    // createImageBitmap 在各浏览器对 EXIF 的处理不一致（有的摆正、
    // 有的不摆正），靠猜会把横拍照片压成躺着的；自己解析+变换才确定。
    async jpegOrientation(file) {
      try {
        const buf = new DataView(
          await file.slice(0, 262144).arrayBuffer())
        if (buf.byteLength < 4 || buf.getUint16(0) !== 0xffd8)
          return { orientation: 1, width: 0, height: 0 }
        let orientation = 1, width = 0, height = 0, off = 2
        while (off + 4 <= buf.byteLength) {
          const marker = buf.getUint16(off)
          if ((marker & 0xff00) !== 0xff00) break
          const len = buf.getUint16(off + 2)
          if (len < 2) break
          if (marker === 0xffe1 && off + 10 <= buf.byteLength
              && buf.getUint32(off + 4) === 0x45786966) {  // "Exif"
            const tiff = off + 10
            const little = buf.getUint16(tiff) === 0x4949
            const u16 = o => buf.getUint16(o, little)
            const u32 = o => buf.getUint32(o, little)
            const ifd = tiff + u32(tiff + 4)
            const count = u16(ifd)
            for (let i = 0; i < count; i++) {
              const entry = ifd + 2 + i * 12
              if (entry + 12 <= buf.byteLength && u16(entry) === 0x0112)
                orientation = u16(entry + 8) || 1
            }
          }
          if ((marker >= 0xffc0 && marker <= 0xffcf)
              && marker !== 0xffc4 && marker !== 0xffc8 && marker !== 0xffcc) {
            height = buf.getUint16(off + 5)
            width = buf.getUint16(off + 7)
          }
          if (marker === 0xffda) break  // SOS，后面是图像数据
          off += 2 + len
        }
        return { orientation, width, height }
      } catch (e) {
        return { orientation: 1, width: 0, height: 0 }
      }
    },
    // 上传前在手机上压缩：长边 1600px、JPEG 0.8（服务器仅 4Mbps，
    // 原图一张 3-8MB 上传要十几秒，压完约 200-500KB）。
    // EXIF 方向按上面解析结果在 canvas 上摆正；若浏览器解码时已经
    // 摆正（解码尺寸与 JPEG 原始尺寸宽高互换），则不再二次旋转。
    // 压缩失败（老浏览器/HEIC 解不了）回退原图，后端大小限制仍在，
    // 后端 clean_upload_image 还会再按 EXIF 摆正兜底。
    async compressPhoto(file) {
      const MAX_EDGE = 1600
      const origName = file.name || 'photo.jpg'
      const fallback = { blob: file, name: origName }
      let bmp = null, url = null
      try {
        const meta = await this.jpegOrientation(file)
        let src, w, h
        if (window.createImageBitmap) {
          bmp = await createImageBitmap(file)
          src = bmp; w = bmp.width; h = bmp.height
        } else {
          url = URL.createObjectURL(file)
          const img = new Image()
          img.src = url
          await img.decode()
          src = img; w = img.naturalWidth; h = img.naturalHeight
        }
        if (!w || !h) return fallback
        let orientation = meta.orientation
        if (orientation >= 5 && meta.width && w === meta.height
            && h === meta.width)
          orientation = 1  // 解码器已摆正，不要再转一次
        const swap = orientation >= 5
        const ow = swap ? h : w, oh = swap ? w : h
        const scale = Math.min(1, MAX_EDGE / Math.max(ow, oh))
        // 已经够小的小 JPEG 不重压，避免二次编码掉清晰度
        // （带 EXIF 方向的除外：原样上传靠后端摆正也没问题）
        if (scale === 1 && file.size <= 350 * 1024
            && (/jpeg/i.test(file.type) || /\.jpe?g$/i.test(origName)))
          return fallback
        const cw = Math.max(1, Math.round(ow * scale))
        const ch = Math.max(1, Math.round(oh * scale))
        const canvas = document.createElement('canvas')
        canvas.width = cw; canvas.height = ch
        const ctx = canvas.getContext('2d')
        ctx.fillStyle = '#fff'  // PNG 透明底转 JPEG 不能变黑底
        ctx.fillRect(0, 0, cw, ch)
        const k = cw / ow
        const M = {  // 原图坐标 -> 摆正后画布坐标的变换矩阵
          1: [k, 0, 0, k, 0, 0], 2: [-k, 0, 0, k, cw, 0],
          3: [-k, 0, 0, -k, cw, ch], 4: [k, 0, 0, -k, 0, ch],
          5: [0, k, k, 0, 0, 0], 6: [0, k, -k, 0, cw, 0],
          7: [0, -k, -k, 0, cw, ch], 8: [0, -k, k, 0, 0, ch],
        }[orientation] || [k, 0, 0, k, 0, 0]
        ctx.setTransform(...M)
        ctx.drawImage(src, 0, 0, w, h)
        const blob = await new Promise(r => canvas.toBlob(r, 'image/jpeg', 0.8))
        if (!blob) return fallback
        // 压完反而更大（小截图等）就用原图，哪个小传哪个
        if (blob.size >= file.size && file.size <= 20 * 1024 * 1024)
          return fallback
        return { blob, name: origName.replace(/\.[^.]+$/, '') + '.jpg' }
      } catch (e) {
        return fallback
      } finally {
        if (bmp && bmp.close) bmp.close()
        if (url) URL.revokeObjectURL(url)
      }
    },
    uploadPhotos(ev) {
      const files = [...(ev.target.files || [])]
      ev.target.value = ''
      if (!files.length) return
      if (files.length > 10)
        return this.flash(new Error('一次最多上传 10 张照片，请分两次上传'))
      return this.lock('upload', () => this.withLoading('准备上传照片…', async () => {
      // 点击时锁定任务/令牌/会话（审查第3轮）：上传识别途中会话失效
      // 换账号后，不能拿新令牌继续传旧任务、识别旧照片
      const tid = this.task.id, reqToken = this.token
      const session = this._sessionSeq || 0
      const alive = () => session === (this._sessionSeq || 0)
      this.busyCount++
      // 之前传了没识别的照片也顺带识别（断点续传），但排在新照片后面
      const oldPending = this.task.photos
        .filter(p => p.status === 'pending').map(p => p.id)
      const newIds = [], fails = []
      try {
        // 逐张压缩→上传：一张失败不拖累其他张，进度逐张显示
        for (let i = 0; i < files.length; i++) {
          if (!alive()) return
          const label = `第 ${i + 1}/${files.length} 张`
          try {
            this.setUploadProgress(label + '：压缩中…')
            const { blob, name } = await this.compressPhoto(files[i])
            if (blob.size > 20 * 1024 * 1024)
              throw new Error('这张照片超过 20MB，请截图后再上传')
            this.setUploadProgress(
              `${label}：上传中（约 ${this.fmtMB(blob.size)}）…`)
            const fd = new FormData()
            fd.append('files', blob, name)
            const ctrl = new AbortController()
            const timer = setTimeout(() => ctrl.abort(), 180000)
            try {
              // 超时覆盖读响应体全程（审查修复第3轮），读体卡死也能释放
              const r = await fetch(`/api/tasks/${tid}/photos`, { method: 'POST',
                signal: ctrl.signal,
                headers: { Authorization: 'Bearer ' + reqToken }, body: fd })
              const d = await r.json().catch(e => {
                if (e?.name === 'AbortError') throw e
                return {} })
              if (!r.ok) throw new Error(d.detail || '上传失败，请重试')
              newIds.push(...(d.photo_ids || []))
            } catch (e) {
              if (e?.name === 'AbortError')
                throw new Error('上传超时：照片可能已传到服务器，请刷新确认，不要重复上传')
              if (e?.message && e.message !== 'Failed to fetch') throw e
              throw new Error('网络连接失败：照片可能已传到服务器，请刷新确认，不要重复上传')
            } finally { clearTimeout(timer) }
          } catch (e) { fails.push(label + '：' + e.message) }
        }
        // 逐张识别，失败继续下一张，最后统一汇报
        const todo = [...newIds, ...oldPending]
        let recognized = 0
        for (let i = 0; i < todo.length; i++) {
          if (!alive()) return
          this.setUploadProgress(
            `识别中：第 ${i + 1}/${todo.length} 张，预计几十秒…`)
          const ok = await this.recognize({ id: todo[i] },
            { fromUpload: true, quiet: true, tid })
          if (ok === true) recognized++
          else if (ok !== 'cancelled')
            fails.push(`第 ${i + 1} 张识别失败，可点照片下方「识别」重试`)
        }
        if (!alive()) return
        await this.refresh(tid).catch(() => {})
        if (fails.length)
          this.flash(new Error(
            `完成 ${recognized} 张，有 ${fails.length} 张没成功：` + fails[0]))
        else if (todo.length)
          this.showMsg(`上传识别完成，共 ${recognized} 张，请到下一步核对词语`)
      } finally {
        this.busyCount = Math.max(0, this.busyCount - 1)
        this.uploadProgress = ''
      }
    }, 0, 1800000)) },
    recognize(p, opts = {}) {
      const tid = opts.tid ?? this.task?.id, session = this._sessionSeq || 0
      // 重新识别先确认、不清撤销栈（审查修复第5轮）：以前点「重新
      // 识别」无确认就覆盖已校对的词，还先把撤销栈清空，改错了
      // 没法恢复。现在：这张照片已有词（尤其改过/勾选过/生成过）
      // 先确认；识别前快照进撤销栈，识别后点「撤销」可恢复旧清单。
      let snap = null
      if (this.task?.id === tid) {
        const oldWords = this.task.words.filter(w => w.photo_id === p.id)
        const edited = oldWords.filter(w => w.modified || w.auto_corrected
          || !w.selected || w.repeat_override || w.pause_override != null
          || w.status === 'done').length
        if (oldWords.length && !confirm(edited
          ? `重新识别会覆盖这张照片的 ${oldWords.length} 个词，其中 ${edited} 个已校对/修改过，改过的词和读音会丢。识别后到第 3 步点「撤销」可恢复。确定重新识别？`
          : `重新识别会覆盖这张照片现在的 ${oldWords.length} 个词。识别后到第 3 步点「撤销」可恢复。确定重新识别？`))
          return Promise.resolve('cancelled')
        snap = JSON.stringify(this.task.words)
        this.undoStack.push(snap)
        if (this.undoStack.length > 20) this.undoStack.shift()
      }
      const alive = () => session === (this._sessionSeq || 0)
        && this.isCurrentTask(tid)
      return this.lock('recognize' + p.id, async () => {
        const run = async () => {
          this.busyCount++
          if (!opts.fromUpload) this.showMsg('识别中，稍等…', 0)
          try {
            const d = await this.api(`/api/photos/${p.id}/recognize`,
              { method: 'POST', timeout: 420000 })
            if (!opts.quiet && alive()) {
              this.showMsg(`识别完成：${d.word_count} 个词，请核对清单`)
              await this.refresh(tid)
            }
            return true
          } catch (e) {
            // 识别失败旧词还在，快照没用了，移除免得撤销栈多一步空撤销
            if (snap && this.task?.id === tid) {
              const i = this.undoStack.lastIndexOf(snap)
              if (i >= 0) this.undoStack.splice(i, 1)
            }
            if (!opts.quiet && alive()) { this.flash(e); await this.refresh(tid).catch(() => {}) }
            return false
          } finally { this.busyCount = Math.max(0, this.busyCount - 1) }
        }
        return opts.fromUpload ? run()
          : this.withLoading('识别中，预计几十秒，请稍等…', run, 0, 480000)
      })
    },
    movePhoto(i, dir) {
      const pid = this.task.photos[i]?.id  // 按照片 id 排队，连移同一张不能移错
      const tid = this.task.id  // 点击时锁定任务，排队中切任务不能移到新任务上
      return this.trackEdit(this.lockQueue('movePhoto', async () => {
      try {
        // 增量移动：另一台设备刚移的照片不被整表覆盖（审查第3轮）
        await this.api(`/api/tasks/${tid}/photos/order`,
          { method: 'POST', body: JSON.stringify({ move_id: pid, dir }) })
        await this.refresh(tid)
      } catch (e) { this.flash(e) }
      }))
    },
    delPhoto(p) { return this.lock('delPhoto' + p.id, async () => {
      const tid = this.task?.id
      if (!confirm('删除这张照片和它识别出的词？删除后不能恢复。')) return
      this.snapshot()
      try { await this.api('/api/photos/' + p.id, { method: 'DELETE' }); await this.refresh(tid) }
      catch (e) { this.flash(e) }
    }) },
    isDup(w) { return !!w.selected && this.dupTexts.has(w.text) },
    keepDuplicates() {
      // 记住「全部保留」（审查修复第5轮）：以前只把本地提示清掉，
      // 下一次刷新/估算就又弹出来。按听写+重复组合记住，同组合
      // 不再提示、点下一步也不再确认；组合变了才重新提示。
      if (!this.task) return
      this.dupKeepSigs = { ...this.dupKeepSigs, [this.task.id]: this.dupSig }
      try {
        localStorage.setItem(
          'dup-keep-' + this.user?.id + '-' + this.task.id, this.dupSig)
      } catch (e) { /* 隐私模式存不了就只记本次打开期间 */ }
      this.showMsg('已全部保留，重复词会重复读；想改主意可重新勾选')
    },
    dedupe() { return this.lock('dedupe', async () => {
      const tid = this.task.id
      // 去重接撤销栈（审查修复第5轮）：以前去重不可撤销，点错了
      // 只能逐个重新勾选。先快照，撤销可恢复全部勾选。
      const snap = JSON.stringify(this.task.words)
      this.undoStack.push(snap)
      if (this.undoStack.length > 20) this.undoStack.shift()
      const dropSnap = () => {
        if (this.task?.id === tid) {
          const i = this.undoStack.lastIndexOf(snap)
          if (i >= 0) this.undoStack.splice(i, 1)
        }
      }
      try {
        const d = await this.api(`/api/tasks/${tid}/dedupe`, { method: 'POST' })
        if (!d.removed) dropSnap()  // 没去掉任何词，不留无意义撤销
        else if (this.isCurrentTask(tid))
          this.showMsg(`已去重，取消勾选 ${d.removed} 个重复词；点错了可点「撤销」恢复`)
        await this.refresh(tid)
      } catch (e) { dropSnap(); this.flash(e) }
    }) },
    statusText(w) {
      return { pending: '待生成', done: '已生成', failed: '生成失败', quota: '额度用完待续' }[w.status] || ''
    },
    taskStatusText(t) {
      if (t?.status === 'exported') return '已生成'
      if (t?.has_stale_export) return '待重新拼接'
      return '草稿'
    },
    taskBadgeClass(t) {
      if (t?.status === 'exported') return 'ok'
      if (t?.has_stale_export) return 'warn'
      return 'draft'
    },
    patchWord(w, patch) {
      // 编辑一发出先本地置待重新拼接（审查修复第2轮）：不能等
      // 400ms 防抖估算回来才改状态，估算失败更不能留旧已生成。
      // 实际无变化/编辑失败时，响应状态/失败刷新会恢复服务器状态。
      const tid = this.task?.id
      this.markLocalStale(tid)
      return this.trackEdit(this.lockQueue('patchWord' + w.id, async () => {
      try {
        const nw = await this.api('/api/words/' + w.id,
          { method: 'PATCH', body: JSON.stringify(patch) })
        // 响应只落回发起时那个任务；已换任务时服务器已保存，
        // 不能把旧任务状态写进新任务，也不能刷新拽人
        if (this.task?.id === tid) {
          this.applyWordResponse(w, nw, tid); this.refreshEstimate() }
        return true
      } catch (e) {
        this.flash(e)
        await this.refresh(tid).catch(() => {})  // 勾选/文本与服务器对齐，不留假状态
        return false
      }
      }))
    },
    refreshEstimate() {
      // 连勾多个词只发一次轻量请求（估算/重复/顺序），不整包拉 135 词
      clearTimeout(this._estTimer)
      this._estTimer = setTimeout(() => this._refreshEstimate(), 400)
    },
    async _refreshEstimate(retry = 0) {
      clearTimeout(this._estTimer)
      if (!this.task) return
      const seq = (this._estSeq = (this._estSeq || 0) + 1)
      const tid = this.task.id
      try {
        const t = await this.api('/api/tasks/' + tid + '/estimate')
        if (seq !== this._estSeq || this.task?.id !== tid) return
        this.task.duplicates = t.duplicates; this.task.estimate = t.estimate
        this.task.status = t.status; this.task.has_stale_export = !!t.has_stale_export
        this.exportsList = t.exports || []
        // 勾选变化会重排其他词的听写顺序/分段，本地一并同步
        const order = new Map(t.word_order.map(([id, sd, seg]) => [id, [sd, seg]]))
        for (const w of this.task.words) {
          const o = order.get(w.id)
          if (o) { w.sort_dict = o[0]; w.segment_no = o[1] }
        }
      } catch (e) {
        // 估算失败重试（审查修复第2轮），不能静默保留旧状态；
        // 本地已先置 stale，重试期间也不会误报已生成。连败后整页
        // 刷新对齐（无编辑在途时），仍失败则保持 stale 安全侧。
        if (seq !== this._estSeq || this.task?.id !== tid) return
        if (retry < 2) {
          clearTimeout(this._estTimer)
          this._estTimer = setTimeout(
            () => this._refreshEstimate(retry + 1), 1200 * (retry + 1))
        } else if (!this._editPromises?.size) {
          await this.refresh(tid).catch(() => {})
        }
      }
    },
    pickReading(w, ci) {
      if (!this.task?.mine || !w.polyphone[ci]) return
      // 改读音立即停旧试听（审查修复第5轮）：旧读音还在响时选新
      // 读音，容易听混到底改没改对
      this.stopPlayer()
      this.readingPick = { taskId: this.task.id, word: w, ci, cands: w.polyphone[ci] }
    },
    applyReading(c) { return this.lock('applyReading', async () => {
      const pick = this.readingPick
      if (!pick) return
      const { taskId, word, ci } = pick
      this.readingPick = null
      // 旧读音框不能在新任务/首页改上一条的词（审查修复第3轮）
      if (!this.isCurrentTask(taskId)
          || !this.task.words.some(w => w.id === word.id))
        return this.flash(new Error('读音选择已过期，请重新点多音字选择'))
      this.stopPlayer()  // 选读音期间又点了试听，落改前再停一次旧声
      const cur = this.task.words.find(w => w.id === word.id)
      const py = [...cur.pinyin]; py[ci] = c
      if (await this.patchWord(cur, { pinyin: py }) && this.isCurrentTask(taskId))
        this.showMsg(`已改读音并记入词语库：${cur.text} ${py.join(' ')}`)
    }) },
    editWord(w) { return this.lock('editWord', async () => {
      const tid = this.task?.id
      const text = prompt('改词语（识别错了改成正确的）', w.text)
      if (!text || text === w.text) return
      this.snapshot(); await this.patchWord(w, { text }); await this.refresh(tid)
    }) },
    wordSettings(w) { return this.lock('wordSettings', async () => {
      const rep = prompt('这个词读几遍（留空就用第 1 步的统一设置）', w.repeat_override ?? '')
      if (rep === null) return
      const pause = prompt('这个词读完停几秒（留空就用第 1 步的统一设置）', w.pause_override ?? '')
      if (pause === null) return
      if ((rep.trim() && !Number.isFinite(Number(rep)))
          || (pause.trim() && !Number.isFinite(Number(pause))))
        return this.flash(new Error('遍数和停顿要填数字，如遍数 3、停顿 5'))
      await this.patchWord(w, {
        repeat_override: rep.trim() === '' ? 0 : Number(rep),
        pause_override: pause.trim() === '' ? -1 : Number(pause) })
    }) },
    addAfter(w) { return this.lock('addAfter', async () => {
      const tid = this.task?.id
      const text = prompt('在「' + w.text + '」后面加一个词', '')
      if (!text) return
      this.snapshot()
      try {
        await this.api(`/api/tasks/${tid}/words`,
          { method: 'POST', body: JSON.stringify({ text, after_id: w.id }) })
        await this.refresh(tid)
      } catch (e) { this.flash(e) }
    }) },
    addWord() { return this.lock('addWord', async () => {
      const tid = this.task?.id, text = this.newWord.trim()
      if (!text) return
      this.snapshot()
      try {
        await this.api(`/api/tasks/${tid}/words`,
          { method: 'POST', body: JSON.stringify({ text }) })
        // 只清发起任务的加词框，不能抹掉老师在新任务刚输入的词
        if (this.task?.id === tid && this.newWord.trim() === text) this.newWord = ''
        await this.refresh(tid)
      } catch (e) { this.flash(e) }
    }) },
    delWord(w) { return this.lock('delWord' + w.id, async () => {
      const tid = this.task?.id; this.snapshot()
      try { await this.api('/api/words/' + w.id, { method: 'DELETE' }); await this.refresh(tid) }
      catch (e) { this.flash(e) } }) },
    mergeNext(w) { return this.lock('mergeNext', async () => {
      const tid = this.task?.id; this.snapshot()
      try { await this.api(`/api/words/${w.id}/merge-next`, { method: 'POST' }); await this.refresh(tid) }
      catch (e) { this.flash(e) }
    }) },
    splitWord(w) { return this.lock('splitWord', async () => {
      const tid = this.task?.id
      const at = prompt(`「${w.text}」在第几个字后拆开（1-${w.text.length - 1}）`, '1')
      if (!at) return
      this.snapshot()
      try {
        await this.api(`/api/words/${w.id}/split`, { method: 'POST', body: JSON.stringify({ at: Number(at) }) })
        await this.refresh(tid)
      } catch (e) { this.flash(e) }
    }) },
    moveWord(w, dir) {
      const tid = this.task.id, wid = w.id
      this.markLocalStale(tid)
      return this.trackEdit(this.lockQueue('moveWord', async () => {
      try {
        await this.api(`/api/tasks/${tid}/words/order`,
          { method: 'POST', body: JSON.stringify({ move_id: wid, dir }) })
        await this.refresh(tid)
      } catch (e) { this.flash(e); await this.refresh(tid).catch(() => {}) }
      }))
    },
    selectAll(v) {
      const tid = this.task.id
      const snap = JSON.stringify(this.task.words)
      this.markLocalStale(tid)
      return this.trackEdit(this.lockQueue('selectAll', async () => {
      // 排队中切了任务：全选仍作用于点击时那份听写，
      // 撤销快照不能塞进新任务的撤销栈（审查第3轮）
      if (this.task?.id === tid) {
        this.undoStack.push(snap)
        if (this.undoStack.length > 20) this.undoStack.shift()
      }
      try {
        await this.api(`/api/tasks/${tid}/select-all`,
          { method: 'POST', body: JSON.stringify({ selected: v }) })
        await this.refresh(tid)
      } catch (e) { this.flash(e); await this.refresh(tid).catch(() => {}) }
      }))
    },
    reshuffle() { return this.lock('reshuffle', async () => {
      const tid = this.task.id
      try {
        await this.api(`/api/tasks/${tid}/reshuffle`, { method: 'POST' })
        if (this.isCurrentTask(tid)) this.orderView = 'dict'
        await this.refresh(tid)
      } catch (e) { this.flash(e) }
    }) },
    toggleShare(uid, on) {
      const tid = this.task.id
      return this.trackEdit(this.lockQueue('toggleShare', async () => {
        // 增量增删 + 点击时锁定任务（审查第3轮）
        await this.patchTask(on ? { shared_add: [uid] } : { shared_remove: [uid] }, tid)
      }))
    },
    async pickVoice(v) {
      this.unlockPlayer()  // 手势内先解锁，异步回来才能出声（iOS）
      const tid = this.task?.id
      if (this._pickingVoice) {
        // 连点同一音色不重复排队试听计费；连点不同音色只认最后一次
        if (this._pickingVoiceId === v.voice_id && this._pickingVoiceTid === tid
            && !this._nextVoice) return
        if (this._nextVoice?.v.voice_id === v.voice_id
            && this._nextVoice?.tid === tid) return
        this.stopPlayer(); this._nextVoice = { v, tid }; return
      }
      this._pickingVoice = true
      this._pickingVoiceId = v.voice_id; this._pickingVoiceTid = tid
      try { await this._pickVoice(v, tid) } finally {
        this._pickingVoice = false
        this._pickingVoiceId = null; this._pickingVoiceTid = null
        if (this._nextVoice) {
          const nv = this._nextVoice; this._nextVoice = null
          // 排队期间已换任务/回首页：旧音色试听作废，不改新任务设置
          if (this.isCurrentTask(nv.tid)) this.pickVoice(nv.v)
        }
      }
    },
    async _pickVoice(v, tid) {
      if (!this.isCurrentTask(tid)) return
      const seq = this.stopPlayer()
      const speed = this.task.settings.speed
      this.task.settings.voice_id = v.voice_id; this.task.settings.voice_name = v.voice_name
      const lt = this.beginLoading('音色试听加载中，请稍等…', 250, 270000)
      try {
        // 保存失败（如另一台设备正在生成）就停：界面已退回旧音色，
        // 再试听新音色会播出与设置不一致的声音，片段还可能取不到
        this.markLocalStale(tid)
        if (!await this.patchTask(
          { settings: { voice_id: v.voice_id, voice_name: v.voice_name } }, tid)) return
        if (!this.isCurrentTask(tid)) return  // 已换任务，不再发计费试听
        const d = await this.api('/api/voices/preview', { method: 'POST', timeout: 210000,
          body: JSON.stringify({ voice_id: v.voice_id, speed }) })
        if (seq !== this._playSeq || !this.isCurrentTask(tid)) return
        this.showMsg('试听音色：' + v.voice_name + '（换音色后需重新批量生成）')
        await this.playUrl(d.clip + '?token=' + this.token, v.voice_name)
      } catch (e) { if (seq === this._playSeq) this.flash(e) }
      finally { this.endLoading(lt) }
    },
    async previewWord(w) {
      const tid = this.task?.id
      if (!this.task?.mine && (w.status !== 'done' || !w.clip_key))
        return this.flash(new Error('共享听写只读，这个词还没生成；复制一份后可生成试听'))
      this.unlockPlayer()
      // 未生成词试听要走重新生成（任务互斥）：连点另一个未生成词时
      // 只排队认最后一次（审查第3轮），不能第二个被 409、第一个又因
      // 序号过期不出声，最后一个声音都没有。已生成词立即播并取消排队。
      if ((w.status !== 'done' || !w.clip_key) && this._previewBusy) {
        // 连点同一未生成词不重复排队重新生成计费
        if (this._previewingId === w.id && !this._nextPreview) return
        if (this._nextPreview?.w.id === w.id) return
        this.stopPlayer(); this._nextPreview = { w, tid }; return
      }
      const seq = this.stopPlayer()
      this.pending['preview' + w.id] = true
      const lt = this.beginLoading('试听加载中，请稍等…', 250, 270000)
      try {
        if (w.status !== 'done' || !w.clip_key) {
          this._previewBusy = true; this._previewingId = w.id
          try {
            const nw = await this.api(`/api/words/${w.id}/regenerate`, { method: 'POST', timeout: 210000 })
            // 试听未生成词同样会让旧导出失效，任务状态一并同步（只落回原任务）
            this.applyWordResponse(w, nw, tid)
          } catch (e) {
            if (w.selected && this.task?.id === tid) {
              this.markLocalStale(tid); this.refreshEstimate() }
            throw e
          } finally { this._previewBusy = false; this._previewingId = null }
        }
        if (seq !== this._playSeq || !this.isCurrentTask(tid)) return
        await this.playUrl('/api/clips/' + w.clip_key + '?token=' + this.token, w.text)
      } catch (e) { if (seq === this._playSeq) this.flash(e) }
      finally {
        this.pending['preview' + w.id] = false; this.endLoading(lt)
        if (this._nextPreview) {
          const np = this._nextPreview; this._nextPreview = null
          if (this.isCurrentTask(np.tid)) this.previewWord(np.w)
        }
      }
    },
    generate() { return this.lock('generate', () => this.withLoading('批量生成中，词语多时预计一两分钟，请稍等…', async () => {
      this.stopPlayer()
      const tid = this.task.id, session = this._sessionSeq || 0
      const alive = () => session === (this._sessionSeq || 0) && this.isCurrentTask(tid)
      this.busyCount++; this.genMsg = '批量生成中…'
      try {
        await this.settleEdits()  // 短编辑未落库不能生成（审查修复第2轮）
        if (!alive()) return
        const d = await this.api(`/api/tasks/${tid}/generate`, { method: 'POST', body: '{}', timeout: 900000 })
        if (!alive()) return  // 已切任务/换账号，结果不能落到新页面
        this.genMsg = `生成成功 ${d.done} 个词` +
          (d.failed.length ? `，失败 ${d.failed.length} 个（已标红，改好后点试听/重新生成）` : '') +
          (d.message ? '。' + d.message : '') + (d.warn ? '。' + d.warn : '')
        await this.refresh(tid)
      } catch (e) {
        if (!alive()) return
        this.flash(e); this.genMsg = '生成未完成：已生成的词已保留，刷新确认后点「继续生成」即可'; await this.refresh(tid).catch(() => {})
      }
      finally { this.busyCount = Math.max(0, this.busyCount - 1) }
    }, 0, 960000)) },
    exportAudio() { return this.lock('export', () => this.withLoading('拼接整段语音中，请稍等…', async () => {
      this.stopPlayer()  // 重新拼接会换文件，先停旧文件播放
      const tid = this.task.id, session = this._sessionSeq || 0
      const alive = () => session === (this._sessionSeq || 0) && this.isCurrentTask(tid)
      this.busyCount++
      try {
        await this.settleEdits()  // 短编辑未落库不能拼接（审查修复第2轮）
        if (!alive()) return
        const d = await this.api(`/api/tasks/${tid}/export`, { method: 'POST', timeout: 720000 })
        if (!alive()) return  // 旧任务导出不能塞进新任务播放器（审查第3轮）
        this.exportsList = d.exports
        this.genMsg = '拼接完成：点下面「播放」先听一遍，确认没问题再下载 MP3 转发到家长微信群'
        await this.refresh(tid)  // 刷新结果含 missing 标注，不能再被导出响应覆盖
      } catch (e) { if (alive()) { this.flash(e); await this.refresh(tid).catch(() => {}) } }
      finally { this.busyCount = Math.max(0, this.busyCount - 1) }
    }, 0, 780000)) },
    exportUrl(e) {
      return `/api/exports/${e.id}/file?name=${encodeURIComponent(e.display_name)}&token=${this.token}`
    },
    exportPlayUrl(e) { return this.exportUrl(e) + '&inline=1' },
    downloadWordlist() { return this.lock('wordlist', async () => {
      // 点击时锁定任务/标题/拼音版/令牌（审查第3轮）：下载途中切任务
      // 不能把旧清单存成新任务的文件名
      const tid = this.task.id, title = this.task.title
      const withPinyin = this.wlPinyin, reqToken = this.token
      const ctrl = new AbortController()
      const timer = setTimeout(() => ctrl.abort(), 60000)
      try {
        // 超时覆盖读响应体全程，读体卡死也能释放锁重试
        const r = await fetch(
          `/api/tasks/${tid}/wordlist.txt?with_pinyin=${withPinyin ? 1 : 0}`,
          { signal: ctrl.signal, headers: { Authorization: 'Bearer ' + reqToken } })
        if (!r.ok) throw new Error('清单导出失败，请重试')
        // BOM + charset=utf-8：手机浏览器/微信打开 txt 不再按 GBK 猜编码乱码
        const text = await r.text()
        const blob = new Blob([text.startsWith('\ufeff') ? text : '\ufeff' + text],
          { type: 'text/plain;charset=utf-8' })
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url; a.download = title + '-词语清单.txt'; a.click()
        setTimeout(() => URL.revokeObjectURL(url), 4000)
      } catch (e) {
        this.flash(e?.name === 'AbortError'
          ? new Error('清单导出超时，请检查网络后重试')
          : (e?.message ? e : new Error('清单导出失败，请重试')))
      } finally { clearTimeout(timer) }
    }) },
    openWordlist() {
      this.showWordlist = true
      // 刚勾选/改顺序就进清单时，本地 sort_dict/分段可能还没等到估算刷新，
      // 打开即拉一次，保证清单与音频/导出 txt 同序
      this._refreshEstimate()
    },
    copyWordlist() { return this.lock('copyWordlist', async () => {
      const tid = this.task.id, withPinyin = this.wlPinyin
      await this._refreshEstimate()  // 复制前与服务器顺序对齐（失败则用本地清单）
      // 刷新途中切了任务/拼音版（审查第3轮）：不能把新任务清单或
      // 另一版清单复制出去还提示成功
      if (this.task?.id !== tid || this.wlPinyin !== withPinyin)
        return this.flash(new Error('清单已变化，请重新点复制'))
      const text = this.wordlistText
      try {
        await navigator.clipboard.writeText(text)
      } catch (e) {
        // 微信内置浏览器等 clipboard 不可用时走 textarea 兜底
        const ta = document.createElement('textarea')
        ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0'
        document.body.appendChild(ta); ta.focus(); ta.select()
        let ok = false
        try { ok = document.execCommand('copy') } catch (e2) { ok = false }
        ta.remove()
        if (!ok) return this.flash(new Error('复制失败，请长按清单手动复制，或导出 txt'))
      }
      this.showMsg('清单已复制，粘贴到微信群即可（' +
        (withPinyin ? '带拼音' : '不带拼音') + '版）')
    }) },
    async loadWordbook() {
      const seq = (this._wordbookSeq = (this._wordbookSeq || 0) + 1)
      try {
        const rows = await this.api('/api/wordbook')
        if (seq === this._wordbookSeq) {  // 旧响应不能让已删词条复活
          this.wordbook = rows; this.wordbookLoaded = true }
      } catch (e) { if (seq === this._wordbookSeq) { this.wordbookLoaded = true; this.flash(e) } }
    },
    delBook(b) { return this.lock('delBook' + b.id, async () => {
      if (!confirm('删除这条纠正记录？以后识别就不再自动按它纠正了。')) return
      try { await this.api('/api/wordbook/' + b.id, { method: 'DELETE' }); await this.loadWordbook() } catch (e) { this.flash(e) } }) },
    promote(b) { return this.lock('promote' + b.id, async () => { try { await this.api(`/api/wordbook/${b.id}/promote`, { method: 'POST' }); await this.loadWordbook() } catch (e) { this.flash(e) } }) },
    loadLogs() { return this.lock('loadLogs', async () => {
      try {
        const q = '/api/admin/logs?lines=200' + (this.logLevel ? '&level=' + this.logLevel : '')
        const d = await this.api(q)
        this.adminLogs = d.lines || []
        this.$nextTick(() => {
          const el = this.$el.querySelector('.logbox')
          if (el) el.scrollTop = el.scrollHeight
        })
      } catch (e) { this.flash(e) }
    }) },
    async copyLogLink() {
      try {
        await navigator.clipboard.writeText(this.logLink)
        this.showMsg('日志链接已复制，发给可乐即可')
      } catch (e) { this.flash(new Error('复制失败，请长按链接手动复制')) }
    },
    regenLogToken() { return this.lock('regenLogToken', async () => {
      if (!confirm('重新生成日志令牌？旧日志链接会立即失效。')) return
      try {
        const d = await this.api('/api/admin/logs/token/regenerate', { method: 'POST' })
        this.logToken = d.token
        this.showMsg('日志令牌已重新生成，旧链接已失效')
      } catch (e) { this.flash(e) }
    }) },
    async copyLogs() {
      try {
        await navigator.clipboard.writeText(this.adminLogs.join('\n'))
        this.showMsg('日志已复制')
      } catch (e) { this.flash(new Error('复制失败，请长按日志手动复制')) }
    },
    async loadAdmin() {
      if (this.user?.role !== 'admin') return
      const session = this._sessionSeq || 0
      const alive = () => session === (this._sessionSeq || 0) && this.user?.role === 'admin'
      this.view = 'admin'
      // 接口并行拉，不再串行等六轮往返（4Mbps 下明显更快）；
      // 音色列表可能触发 MiniMax 刷新较慢，单独异步更新不拖住整页
      this.api('/api/voices/all', { timeout: 90000 })
        .then(v => { if (alive()) this.voicesCache = v }).catch(() => {})
      const [book, users, usage, key, lt] = await Promise.all([
        this.api('/api/wordbook').catch(() => null),
        this.api('/api/admin/users').catch(() => []),
        this.api('/api/admin/usage').catch(() => null),
        this.api('/api/admin/minimax-key').catch(() => null),
        this.api('/api/admin/logs/token').catch(() => null),
      ])
      if (!alive()) return
      if (book) { this.wordbook = book; this.wordbookLoaded = true }
      this.adminLoaded = true
      this.adminUsers = users
      this.adminUsage = usage
      this.minimaxKey = key
      this.logToken = lt?.token || ''
    },
    saveMinimaxKey() { return this.lock('saveKey', async () => {
      this.busyCount++; this.keyMsg = ''
      try {
        this.minimaxKey = await this.api('/api/admin/minimax-key', {
          method: 'POST', body: JSON.stringify({ api_key: this.minimaxKeyInput.trim() }) })
        this.minimaxKeyInput = ''
        this.keyOk = true; this.keyMsg = '密钥已保存（加密存储）。点「测试连接」确认能用。'
      } catch (e) { this.keyOk = false; this.keyMsg = e.message } finally { this.busyCount = Math.max(0, this.busyCount - 1) }
    }) },
    testMinimaxKey() { return this.lock('testKey', async () => {
      this.busyCount++; this.keyMsg = ''
      try {
        const d = await this.api('/api/admin/minimax-key/test', { method: 'POST', timeout: 90000 })
        this.keyOk = !!d.ok; this.keyMsg = d.message
      } catch (e) { this.keyOk = false; this.keyMsg = e.message } finally { this.busyCount = Math.max(0, this.busyCount - 1) }
    }) },
    clearMinimaxKey() { return this.lock('clearKey', async () => {
      if (!confirm('清除页面保存的 MiniMax 密钥？清除后识别和合成将不可用（除非环境变量已配置）。')) return
      this.busyCount++; this.keyMsg = ''
      try {
        this.minimaxKey = await this.api('/api/admin/minimax-key', { method: 'DELETE' })
        this.keyOk = true; this.keyMsg = '页面密钥已清除'
      } catch (e) { this.keyOk = false; this.keyMsg = e.message } finally { this.busyCount = Math.max(0, this.busyCount - 1) }
    }) },
    refreshVoices() { return this.lock('refreshVoices', async () => {
      this.busyCount++
      try {
        this.voicesCache = await this.api('/api/voices/all?force=1', { timeout: 90000 })
        this.showMsg('音色列表已刷新，共 ' + (this.voicesCache.voices?.length || 0) + ' 个')
      } catch (e) { this.flash(e) } finally { this.busyCount = Math.max(0, this.busyCount - 1) }
    }) },
    createUser() { return this.lock('createUser', async () => {
      try {
        await this.api('/api/admin/users', { method: 'POST', body: JSON.stringify(this.newUser) })
        this.showMsg('账号已创建，把账号密码告诉老师即可')
        this.newUser = { username: '', password: '', display_name: '' }; await this.loadAdmin()
      } catch (e) { this.flash(e) }
    }) },
    resetPw(u) { return this.lock('resetPw' + u.id, async () => {
      const pw = prompt('给 ' + u.username + ' 设置新密码', '')
      if (!pw) return
      try {
        await this.api('/api/admin/users/' + u.id, { method: 'PATCH', body: JSON.stringify({ password: pw }) })
        this.showMsg('密码已重置')
      } catch (e) { this.flash(e) }
    }) },
    toggleUser(u) { return this.lock('toggleUser' + u.id, async () => {
      try {
        await this.api('/api/admin/users/' + u.id,
          { method: 'PATCH', body: JSON.stringify({ active: u.active ? 0 : 1 }) })
        await this.loadAdmin()
      } catch (e) { this.flash(e) }
    }) },
  },
}
</script>

<style>
/* ============================================================
   设计系统：借鉴 Apple HIG（六年级语文老师手机端）
   系统蓝 #007AFF · 系统灰分组背景 #F2F2F7 · inset grouped 列表
   毛玻璃材质吸顶栏 · SF 字体栈 · 大标题层级 · iOS 控件
   ============================================================ */
* { box-sizing: border-box; }
/* overflow-x:hidden 会让 sticky 失效，用 clip（不产生滚动容器）；旧浏览器回退 hidden */
html, body { overflow-x: hidden; overflow-x: clip; }
:root {
  color-scheme: light dark;
  --topnav-h: 61px;  /* 顶栏实高：8+44+8+1 边框，搜索吸顶据此对齐 */
  --sticky-bg: #f6f7f9;
  --bg: #f2f2f7;
  --surface: #ffffff;
  --surface-2: #e9e9ee;
  --surface-3: #d9d9e0;
  --border: rgba(60,60,67,.14);
  --border-strong: rgba(60,60,67,.3);
  --text: #000000;
  --text-2: rgba(60,60,67,.75);  /* 审查第5轮：.62 时 13px 说明字对底色仅 3.46:1 */
  --text-3: rgba(60,60,67,.34);
  /* --primary 是填充色（白字压在上面），--primary-text 是文字色（压在底色上）：
     两者分开，深浅×四主题色下小字与白字按钮才能同时 ≥4.5:1（审查第5轮逐色核算） */
  --primary: #006fe0;
  --primary-text: #005ec4;
  --primary-press: #0057b8;
  --primary-soft: rgba(0,111,224,.12);
  --on-primary: #ffffff;
  --accent: #bf3200;  /* 多音字：重复词黄底上拼音小字也 ≥4.5:1 */
  --accent-soft: rgba(255,149,0,.16);
  --ok: #1a6b2e;
  --ok-soft: rgba(52,199,89,.16);
  --warn: #a05a00;
  --warn-soft: rgba(255,149,0,.14);
  --warn-border: rgba(255,149,0,.45);
  --danger: #c40012;
  --danger-soft: rgba(255,59,48,.12);
  --shadow-card: 0 1px 3px rgba(0,0,0,.04);
  --shadow-pop: 0 12px 36px rgba(15,23,38,.22);
  --r-s: 12px; --r-m: 14px; --r-l: 20px; --r-pill: 999px;
}
body { margin: 0; background: var(--bg); color: var(--text); font-size: 16px;
  line-height: 1.55;
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB",
    "Microsoft YaHei", sans-serif;
  -webkit-font-smoothing: antialiased; }
.wrap { max-width: 860px; margin: 0 auto;
  padding: 12px 12px calc(20px + env(safe-area-inset-bottom)); }
h1 { font-size: 26px; margin: 0; letter-spacing: .02em; }
h3 { font-size: 18px; margin: 20px 0 8px; letter-spacing: .01em; }
h4 { font-size: 16px; margin: 18px 0 8px; }
p { margin: 8px 0; }
.muted { color: var(--text-2); font-size: 13px; }
.sp { flex: 1; }
:focus-visible { outline: 2px solid var(--primary-text); outline-offset: 2px; }
::placeholder { color: var(--text-2); opacity: 1; }

/* ---------- 按钮：圆角矩形，主/次/危险三级 ---------- */
button { font: inherit; font-size: 15px; cursor: pointer; white-space: nowrap;
  flex: 0 0 auto; min-height: 44px; padding: 9px 16px;
  border: 1px solid var(--border-strong); border-radius: var(--r-s);
  background: var(--surface); color: var(--text);
  transition: background .15s, border-color .15s, transform .05s; }
button:active:not(:disabled) { transform: scale(.985); background: var(--surface-2); }
button.primary { background: var(--primary); color: var(--on-primary);
  border-color: var(--primary); font-weight: 600;
  box-shadow: 0 2px 8px rgba(47,95,208,.28); }
button.primary:active:not(:disabled) { background: var(--primary-press); }
button.big { min-height: 52px; padding: 12px 22px; font-size: 16px;
  border-radius: var(--r-m); max-width: 100%; white-space: normal;
  overflow-wrap: anywhere; line-height: 1.35; }
button.on { background: var(--primary); color: var(--on-primary);
  border-color: var(--primary); font-weight: 600; }
button.danger { color: var(--danger); border-color: var(--border);
  background: var(--surface); }
button.danger:active:not(:disabled) { background: var(--danger-soft); }
button:disabled { opacity: .6; box-shadow: none; cursor: default; }  /* .45 时禁用按钮字几乎看不清 */

/* ---------- 输入 ---------- */
input, select { font: inherit; font-size: 16px; min-height: 46px;
  padding: 10px 12px; border: 1px solid var(--border-strong);
  border-radius: var(--r-s); background: var(--surface); color: var(--text);
  min-width: 0; }
input:focus, select:focus { border-color: var(--primary-text); outline: none;
  box-shadow: 0 0 0 3px var(--primary-soft); }
input[type=checkbox] { min-height: 0; width: 22px; height: 22px;
  vertical-align: -5px; flex: 0 0 auto; accent-color: var(--primary-text);
  box-shadow: none; }
input.title { font-size: 17px; font-weight: 700; }
input[type=range] { accent-color: var(--primary-text); }
input[type=range]::-webkit-slider-thumb { width: 26px; height: 26px; }
label { display: block; margin: 14px 0; font-size: 15px; }
label input[type=range] { width: 100%; min-height: 44px; margin: 0; padding: 0;
  border: 0; box-shadow: none; }
label input:not([type=checkbox]):not([type=range]) { max-width: 100%; }
.block-input { display: block; width: 100%; margin-top: 8px; }
select { min-height: 44px; }

/* ---------- 卡片与行 ---------- */
.card { background: var(--surface); border: 1px solid var(--border);
  border-radius: var(--r-m); padding: 16px; margin: 12px 0;
  box-shadow: var(--shadow-card); }
.card.row { flex-wrap: wrap; }
.row { display: flex; gap: 8px; align-items: center; margin: 8px 0; }
.row.wrap { flex-wrap: wrap; }
.row input:not([type=checkbox]):not([type=range]) { flex: 1 1 auto; min-width: 0; }
fieldset.card { min-width: 0; }
fieldset:disabled { opacity: .75; }

/* ---------- 徽标 / 标签 / 状态（语义色统一） ---------- */
.badge { display: inline-flex; align-items: center; gap: 4px;
  font-size: 12px; font-weight: 600; line-height: 1; white-space: nowrap;
  padding: 4px 9px; border-radius: var(--r-pill);
  background: var(--surface-2); color: var(--text-2); }
.badge.ok { background: var(--ok-soft); color: var(--ok); }
.badge.warn { background: var(--warn-soft); color: var(--warn); }
.badge.draft { background: var(--surface-2); color: var(--text-2); }
.tag { font-size: 12px; font-weight: 600; white-space: nowrap;
  padding: 3px 9px; border-radius: var(--r-pill);
  background: var(--primary-soft); color: var(--primary-text); }
.tag.red { background: var(--danger-soft); color: var(--danger); }
.tag.gray { background: var(--surface-2); color: var(--text-2); }
.undo-auto { min-height: 44px; padding: 8px 12px; font-size: 14px; }
.status { font-size: 12px; font-weight: 600; white-space: nowrap;
  padding: 3px 9px; border-radius: var(--r-pill);
  background: var(--surface-2); color: var(--text-2); }
.status.done { background: var(--ok-soft); color: var(--ok); }
.status.failed, .status.quota { background: var(--danger-soft);
  color: var(--danger); }
.status:empty { display: none; }

/* ---------- 提示 ---------- */
.msg { color: var(--ok); background: var(--ok-soft);
  padding: 10px 14px; border-radius: var(--r-s); font-size: 15px; }
.err { color: var(--danger); }
.alert { background: var(--warn-soft); border: 1px solid var(--warn-border);
  color: var(--text); border-radius: var(--r-m); padding: 12px 14px;
  margin: 12px 0; font-size: 15px; }
.alert .row { margin-bottom: 0; }
.stale-alert { border-left: 5px solid var(--warn-border); font-weight: 500; }
.empty { text-align: center; color: var(--text-2); font-size: 15px;
  padding: 36px 20px; background: var(--surface);
  border: 1px dashed var(--border-strong); border-radius: var(--r-m);
  margin: 12px 0; }
/* 提示横幅避让吸顶栏（审查修复第5轮）：默认落在顶栏下方，
   首页再让开吸顶搜索框，任务页让开返回+标题+步骤条吸顶头；
   成功提示不挡点击，错误提示可点关闭但不再盖吸顶按钮 */
.toast, .toast-err { position: fixed;
  top: calc(70px + env(safe-area-inset-top)); left: 12px; right: 12px;
  z-index: 90; max-width: 560px; margin: 0 auto;
  border-radius: var(--r-m); box-shadow: var(--shadow-pop);
  overflow-wrap: anywhere; }
.toast { pointer-events: none; }
.toast-home { top: calc(134px + env(safe-area-inset-top)); }
.toast-task { top: calc(124px + env(safe-area-inset-top)); }
.toast-err { background: var(--danger-soft); color: var(--danger);
  padding: 12px 14px; font-size: 15px; }

/* ---------- 登录 / 首次设置 ---------- */
.login { max-width: 400px; margin: 10vh auto 0; padding: 32px 24px 24px;
  display: flex; flex-direction: column; gap: 12px; text-align: center;
  border-radius: var(--r-l); }
.brand-mark { width: 60px; height: 60px; margin: 0 auto 2px;
  border-radius: 18px; background: var(--primary); color: var(--on-primary);
  font-size: 30px; font-weight: 700; line-height: 60px;
  box-shadow: 0 6px 16px rgba(47,95,208,.32); }
.login .muted { margin: 0 0 6px; font-size: 14px; }
.login input { width: 100%; min-height: 50px; }
.login .primary { min-height: 52px; font-size: 17px; border-radius: var(--r-m); }
.login .err { margin: 0; font-size: 14px; }

/* ---------- 顶部导航（吸顶不透明） ---------- */
header.topnav { position: sticky; top: 0; z-index: 30;
  display: flex; gap: 6px; align-items: center; flex-wrap: nowrap;
  margin: -12px -12px 6px;
  padding: calc(8px + env(safe-area-inset-top)) 12px 8px;
  background: var(--sticky-bg); border-bottom: 1px solid var(--border); }
header.topnav b { font-size: 17px; white-space: nowrap; margin-right: 2px; }
header.topnav button { min-height: 44px; padding: 8px 13px; font-size: 15px;
  border-color: transparent; background: transparent; color: var(--text-2);
  border-radius: var(--r-pill); }
header.topnav button.on { background: var(--primary-soft);
  color: var(--primary-text); border-color: transparent; font-weight: 700; }
header .muted { max-width: 110px; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }

/* ---------- 首页 ---------- */
.home-tools { position: sticky;
  top: calc(var(--topnav-h) + env(safe-area-inset-top)); z-index: 29;
  margin: 0 -12px; padding: 8px 12px;
  background: var(--sticky-bg); border-bottom: 1px solid var(--border); }
.home-tools input { flex: 1 1 auto; width: 100%; border-radius: var(--r-pill);
  padding-left: 16px; background: var(--surface-2); border-color: transparent; }
.home-tools input:focus { background: var(--surface); }
.new-task-btn { display: block; width: 100%; min-height: 54px;
  margin: 14px 0 6px; border-radius: var(--r-m);
  font-size: 17px; font-weight: 700; }
.task-card { cursor: pointer; -webkit-touch-callout: none; user-select: none;
  -webkit-user-select: none; touch-action: pan-y; padding: 14px 16px;
  margin: 10px 0; }
.task-card:active { background: var(--surface-2); }
.task-card.opening { opacity: .65; pointer-events: none; }
.task-card.open-blocked { opacity: .65; }
.task-title { min-width: 0; overflow-wrap: anywhere; }
.task-title b { font-size: 16px; }
.task-title .muted { margin-top: 3px; display: flex; gap: 6px;
  align-items: center; flex-wrap: wrap; }

/* ---------- 任务详情吸顶头 + 步骤条 ---------- */
.taskpage { padding-bottom: calc(92px + env(safe-area-inset-bottom)); }  /* 底部步栏 73px+安全区 */
.task-head { position: sticky; top: 0; z-index: 30;
  margin: -12px -12px 8px;
  padding: calc(8px + env(safe-area-inset-top)) 12px 8px;
  background: var(--sticky-bg); border-bottom: 1px solid var(--border); }
.task-head .taskbar { margin: 0; }
.task-head input.title { flex: 1 1 auto; min-width: 0; width: auto;
  min-height: 44px; margin: 0; border-color: transparent;
  background: var(--surface-2); }
.task-head input.title:focus { background: var(--surface);
  border-color: var(--primary-text); }
.task-actions { margin: 2px 0 0; }
.task-actions button { min-height: 44px; font-size: 14px; }
.steps { display: flex; list-style: none; margin: 10px 0 2px; padding: 0;
  gap: 2px; }
.steps li { flex: 1; position: relative; display: flex;
  flex-direction: column; align-items: center; gap: 4px;
  padding: 2px; color: var(--text-2); font-size: 12px; text-align: center;
  cursor: default; user-select: none; }
/* 步骤间连接线 */
.steps li::before { content: ""; position: absolute; top: 14px;
  left: calc(-50% + 18px); right: calc(50% + 18px); height: 2px;
  background: var(--border-strong); border-radius: 2px; }
.steps li:first-child::before { display: none; }
.steps li.done::before, .steps li.cur::before { background: var(--ok); }
.steps li .dot { position: relative; width: 28px; height: 28px;
  border-radius: 50%; border: 2px solid var(--border-strong);
  display: flex; align-items: center; justify-content: center;
  font-weight: 700; font-size: 13px; background: var(--surface);
  color: var(--text-2); }
.steps li.cur { color: var(--primary-text); font-weight: 700; }
.steps li.cur .dot { border-color: var(--primary); background: var(--primary);
  color: var(--on-primary); box-shadow: 0 0 0 4px var(--primary-soft); }
.steps li.done { color: var(--ok); }
.steps li.done .dot { border-color: var(--ok); background: var(--ok-soft);
  color: var(--ok); }
.steps .sname { white-space: nowrap; }
.stepbar { position: fixed; left: 0; right: 0; bottom: 0; z-index: 20;
  display: flex; align-items: center; gap: 10px;
  padding: 10px 14px calc(10px + env(safe-area-inset-bottom));
  background: var(--sticky-bg); border-top: 1px solid var(--border); }
.stepbar .big { flex: 1 1 auto; max-width: 420px; }
.step-prev { min-height: 52px; border-radius: var(--r-m); }

/* ---------- 设置步 ---------- */
fieldset.card label { margin: 16px 0; }
fieldset.card label b { color: var(--primary-text);
  font-variant-numeric: tabular-nums; }
fieldset.card .row.wrap > span { font-weight: 600; margin-right: 2px; }
fieldset.card .row.wrap button { border-radius: var(--r-pill);
  min-height: 44px; padding: 8px 16px; }
.shuffle-box { border: 1px solid var(--border); border-radius: var(--r-m);
  padding: 12px 14px; margin-top: 12px; min-width: 0;
  background: var(--surface-2); }
.shuffle-box label { display: inline-flex; align-items: center; gap: 7px;
  min-height: 44px; margin: 0 12px 0 0; font-weight: 600; }
.shuffle-box p { margin: 6px 0 0; }
.shuffle-box legend { font-weight: 700; padding: 0 6px; font-size: 15px; }
.summary ul { margin: 8px 0; padding-left: 20px; line-height: 1.95;
  font-size: 15px; }
.summary li, .card p { overflow-wrap: anywhere; }
.wordpreview { line-height: 1.95; word-break: break-all; font-size: 15px; }
details summary { min-height: 44px; display: flex; align-items: center;
  cursor: pointer; font-weight: 600; color: var(--primary-text); }
.share-label { display: inline-flex; align-items: center; gap: 5px;
  margin: 4px 10px 4px 0; min-height: 44px; }

/* ---------- 选照片 ---------- */
.upload { display: block; text-align: center; padding: 26px 12px;
  border: 2px dashed var(--border-strong); border-radius: var(--r-m);
  background: var(--primary-soft); color: var(--primary-text); font-weight: 600;
  cursor: pointer; margin: 12px 0; font-size: 17px; }
.upload.disabled { opacity: .85; pointer-events: none; }  /* 上传中文字本身是进度提示，不能太淡 */
.photos { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.photo { min-width: 0; background: var(--surface);
  border: 1px solid var(--border); border-radius: var(--r-m);
  padding: 8px; box-shadow: var(--shadow-card); }
.photo img { width: 100%; height: 168px; object-fit: cover;
  border-radius: var(--r-s); background: var(--surface-2); display: block; }
.photo .muted { margin: 8px 2px 2px; }
.photo .row { flex-wrap: wrap; margin: 6px 0 2px; }
.photo .row button { min-height: 44px; min-width: 44px; padding: 8px 12px; font-size: 14px; }

/* ---------- 词语行（拼音排版） ---------- */
/* 词语卡固定两行（方案A）：上行勾选/序号/词语+右上状态，
   下行按钮等宽平分，位置不随词长变化，扫读落点固定 */
.word { display: flex; flex-direction: column; gap: 8px;
  background: var(--surface); border: 1px solid var(--border);
  border-radius: var(--r-m); padding: 10px 12px; margin: 6px 0;
  box-shadow: var(--shadow-card); }
.word-main { display: flex; gap: 6px; align-items: center; min-width: 0; }
.word-main .status { margin-left: auto; align-self: flex-start;
  flex: 0 0 auto; margin-top: 2px; }
.word-tags { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
.word-actions { display: flex; gap: 8px; }
.word-actions button { flex: 1 1 0; min-width: 0; min-height: 44px;
  height: 44px; padding: 8px 6px; font-size: 14px; }
.word-more { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.word-more button { min-width: 0; min-height: 44px; padding: 8px 6px;
  font-size: 14px; white-space: normal; overflow-wrap: anywhere; }
.word-more button.danger { grid-column: 1 / -1; }
.word.dup { border-color: var(--warn-border); background: var(--warn-soft); }
.word.off .chars, .word.off .idx { opacity: .6; }
.idx { color: var(--text-2); width: 24px; text-align: right; flex: 0 0 auto;
  font-variant-numeric: tabular-nums; font-size: 14px; }
.chars { display: flex; gap: 2px; flex-wrap: wrap; flex: 1 1 auto;
  min-width: 0; }
.char { display: inline-flex; flex-direction: column; align-items: center;
  min-width: 40px; padding: 2px 2px 1px; border-radius: 8px; flex: 0 0 auto; }
.char .py { font-size: 12px; color: var(--text-2); line-height: 1.25;
  letter-spacing: .01em; white-space: nowrap; }
.char .hz { font-size: 22px; font-weight: 500; line-height: 1.3; }
.char.poly { background: var(--accent-soft); cursor: pointer;
  min-width: 44px; min-height: 44px; justify-content: center; }
.char.poly .hz { color: var(--accent); font-weight: 700;
  text-decoration: underline dotted; text-underline-offset: 4px; }
.char.poly .py { color: var(--accent); font-weight: 700; }
.check-hit { display: inline-flex; align-items: center;
  justify-content: center; width: 44px; height: 44px; margin: 0;
  flex: 0 0 auto; cursor: pointer; }
.segment-head { font-weight: 700; font-size: 14px; color: var(--primary-text);
  background: var(--primary-soft); border-radius: var(--r-s);
  padding: 9px 12px; margin: 16px 0 8px; }
/* 筛选片 */
.row.wrap > button { border-radius: var(--r-pill); }

/* ---------- 播放卡 / 播放条 ---------- */
.actions-col { margin: 12px 0; }
.action-main { width: 100%; min-height: 56px; font-size: 17px; }
.actions .big { flex: 1 1 200px; }
.action-link { flex: 1 1 200px; display: flex; text-decoration: none; }
.action-sub { flex: 1 1 200px; min-height: 52px; width: 100%; }
.player-card { padding: 18px 16px; }
.player-card audio { display: none; }
.player-title { margin: 0 0 10px; font-size: 17px; }
.filename { min-width: 0; word-break: break-all; font-size: 15px;
  font-weight: 600; }
.seg-row button, .rate-row button { border-radius: var(--r-pill);
  min-height: 44px; padding: 8px 16px; }
.rate-row button { min-width: 64px; }
.player-row { display: flex; align-items: center; gap: 14px;
  margin: 12px 0 2px; }
.play-btn { min-height: 56px; min-width: 136px; font-size: 18px;
  padding: 12px 26px; border-radius: var(--r-pill); }
.player-time { font-variant-numeric: tabular-nums; font-size: 16px;
  color: var(--text-2); }
.seek { width: 100%; min-height: 44px; margin: 0; padding: 0; border: 0;
  box-shadow: none; background: transparent; }
.wrap.has-playbar { padding-bottom: calc(148px + env(safe-area-inset-bottom)); }
.playbar { position: fixed; left: 12px; right: 12px; z-index: 80;
  bottom: calc(12px + env(safe-area-inset-bottom)); max-width: 560px;
  margin: 0 auto; background: var(--surface);
  border: 1px solid var(--border); border-radius: var(--r-l);
  padding: 12px 14px 6px; box-shadow: var(--shadow-pop); }
.playbar.above-stepbar { bottom: calc(88px + env(safe-area-inset-bottom)); }
.playbar-row { display: flex; align-items: center; gap: 12px; }
.playbar-toggle { min-height: 52px; min-width: 108px; font-size: 16px;
  border-radius: var(--r-pill); }
.playbar-main { flex: 1 1 auto; min-width: 0; }
.playbar-title { font-weight: 700; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
.playbar-time { color: var(--text-2);
  font-variant-numeric: tabular-nums; font-size: 13px; }
.playbar-stop { min-height: 52px; min-width: 84px; font-size: 15px;
  border-radius: var(--r-pill); color: var(--danger);
  border-color: transparent; background: var(--danger-soft);
  font-weight: 700; }
.playbar-seek { min-height: 44px; }
.play-sheet { position: fixed; left: 12px; right: 12px; z-index: 85;
  bottom: calc(88px + env(safe-area-inset-bottom)); max-width: 560px;
  margin: 0 auto; box-shadow: var(--shadow-pop); border-radius: var(--r-m); }
.reading-sheet { position: fixed; left: 12px; right: 12px; z-index: 86;
  bottom: calc(88px + env(safe-area-inset-bottom)); max-width: 560px;
  margin: 0 auto; background: var(--surface);
  border: 1px solid var(--warn-border); border-radius: var(--r-l);
  padding: 16px; box-shadow: var(--shadow-pop); font-size: 16px; }
.reading-sheet .row { margin-bottom: 0; }
.reading-sheet button.big { flex: 1 1 72px; }

/* ---------- 底部功能框 / 弹窗 ---------- */
.sheet-mask { position: fixed; inset: 0; z-index: 95;
  background: rgba(12,17,26,.5); display: flex; align-items: flex-end;
  justify-content: center; overscroll-behavior: none; }
.sheet { background: var(--surface); width: 100%; max-width: 560px;
  max-height: 86vh; max-height: 86dvh; overflow-y: auto;
  overscroll-behavior: contain; border-radius: 20px 20px 0 0;
  padding: 10px 16px calc(16px + env(safe-area-inset-bottom));
  display: flex; flex-direction: column; gap: 10px;
  box-shadow: var(--shadow-pop); }
.sheet::before { content: ""; width: 40px; height: 5px; margin: 2px auto 4px;
  border-radius: var(--r-pill); background: var(--border-strong);
  flex: 0 0 auto; }
.sheet-head { text-align: center; padding-bottom: 6px;
  overflow-wrap: anywhere; }
.sheet-head b { font-size: 17px; }
.sheet-head .muted { margin-top: 4px; }
.sheet-btn { min-height: 52px; font-size: 16px; border-radius: var(--r-m);
  width: 100%; border-color: transparent; background: var(--surface-2);
  white-space: normal; overflow-wrap: anywhere; line-height: 1.35;
  text-align: center; }
.sheet-btn.primary { background: var(--primary); }
.sheet-btn.danger { color: var(--danger); background: var(--danger-soft);
  border-color: transparent; font-weight: 600; }
.sheet-row { gap: 10px; margin: 0; }
.sheet-row .sheet-btn { flex: 1 1 0; }
.sheet-link { display: flex; align-items: center; justify-content: center;
  color: inherit; text-decoration: none; }
.sheet-share { border: 1px solid var(--border); border-radius: var(--r-m);
  padding: 10px 14px; background: var(--surface-2); }
.sheet-cancel { background: var(--surface-3); font-weight: 600; }
.sheet input[type=password] { width: 100%; }
.sheet .err { margin: 0; font-size: 14px; }
/* 查看清单 */
.wl-sheet { max-height: 88vh; max-height: 88dvh; }
.wl-toggle { justify-content: center; margin: 0; }
.wl-toggle button { flex: 1 1 140px; min-height: 46px; font-size: 15px; }
.wl-list { overflow-y: auto; min-height: 0; overscroll-behavior: contain; border: 1px solid var(--border);
  border-radius: var(--r-m); padding: 4px 14px; }
.wl-row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap;
  padding: 8px 0; border-bottom: 1px solid var(--border); }
.wl-row:last-child { border-bottom: 0; }
.wl-row .idx { width: 34px; }
.wl-py { font-size: 14px; }

/* ---------- 管理页 / 词语库 ---------- */
.admin-form { display: grid; grid-template-columns: 1fr 1fr; gap: 10px;
  margin: 10px 0; }
.admin-form input { width: 100%; }
.admin-form .big { grid-column: 1 / -1; }
.usage-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px;
  text-align: center; margin-bottom: 10px; }
.usage-grid > div { background: var(--surface-2);
  border-radius: var(--r-m); padding: 12px 4px; }
.usage-grid b { display: block; font-size: 20px; color: var(--primary-text);
  font-variant-numeric: tabular-nums; }
.usage-grid span { color: var(--text-2); font-size: 12px; }
.logbox { max-height: 420px; overflow: auto;
  font-family: ui-monospace, Menlo, Consolas, monospace;
  font-size: 11px; line-height: 1.55; background: #11161f; color: #cbd5e1;
  border-radius: var(--r-s); padding: 12px; white-space: pre-wrap;
  word-break: break-all; }
pre { overflow: auto; font-size: 12px; white-space: pre-wrap;
  word-break: break-all; }
audio { max-width: 100%; height: 44px; flex: 1 1 160px; min-width: 0; }

/* ---------- loading ---------- */
.loading-overlay { position: fixed; inset: 0; z-index: 100;
  background: rgba(12,17,26,.55); display: flex; align-items: center;
  justify-content: center; padding: 20px; touch-action: none; }
.loading-box { background: var(--surface); border-radius: var(--r-l);
  padding: 30px 24px; text-align: center; max-width: 320px; width: 100%;
  box-shadow: var(--shadow-pop); }
.spinner { width: 44px; height: 44px; margin: 0 auto 16px;
  border-radius: 50%; border: 5px solid var(--primary-soft);
  border-top-color: var(--primary-text); animation: spin .8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.loading-text { font-size: 17px; font-weight: 700; margin: 0 0 6px; }
.loading-sub { color: var(--text-2); font-size: 13px; margin: 0; }

/* 135 词长列表：屏外行跳过渲染，滚动不卡 */
.word, .task-card { content-visibility: auto;
  contain-intrinsic-size: auto 68px; }
.grouped .card, .wl-row { content-visibility: auto;
  contain-intrinsic-size: auto 52px; }

@media (max-width: 480px) {
  .wrap { padding: 10px 10px calc(18px + env(safe-area-inset-bottom)); }
  header.topnav { gap: 2px; margin: -10px -10px 6px;
    padding: calc(8px + env(safe-area-inset-top)) 10px 8px;
    overflow-x: auto; scrollbar-width: none; }
  header.topnav::-webkit-scrollbar { display: none; }
  header.topnav button { flex: 0 0 auto; }
  /* 加了「主题」入口：375px 隐藏品牌字，按钮收紧，单行放下 */
  header.topnav b { display: none; }
  header .sp { display: none; }
  header.topnav button { padding: 8px 9px; font-size: 14px; }
  /* 375px 单行放下：隐藏显示名，吸顶不占两行 */
  .topnav-name { display: none; }
  .home-tools { margin: 0 -10px; padding: 8px 10px; }
  .task-head { margin: -10px -10px 8px;
    padding: calc(8px + env(safe-area-inset-top)) 10px 8px; }
  .steps li { font-size: 12px; }
  .card { padding: 14px; }
  button.big { padding: 12px 14px; }
  .play-btn { min-width: 122px; }
  .stepbar { padding-left: 10px; padding-right: 10px; }
  .step-prev { padding: 10px; }
  .admin-form { grid-template-columns: 1fr; }
  .usage-grid { grid-template-columns: repeat(2, 1fr); }
  .photo .row button { padding: 8px 10px; min-width: 44px; }
  .login { margin-top: 7vh; }
}

/* ---------- 深色：暖灰蓝底，不是简单反色 ---------- */
:root[data-theme="dark"] {
    --sticky-bg: #15181d;
    --bg: #000000;
    --surface: #1c1c1e;
    --surface-2: #2c2c2e;
    --surface-3: #3a3a3c;
    --border: rgba(84,84,88,.4);
    --border-strong: rgba(84,84,88,.65);
    --text: #ffffff;
    --text-2: rgba(235,235,245,.62);
    --text-3: rgba(235,235,245,.34);
    --primary: #0070e0;
    --primary-text: #409cff;
    --primary-press: #005fd0;
    --primary-soft: rgba(64,156,255,.18);
    --accent: #ff9f0a;
    --accent-soft: rgba(255,159,10,.18);
    --ok: #30d158;
    --ok-soft: rgba(48,209,88,.18);
    --warn: #ffd60a;
    --warn-soft: rgba(255,214,10,.14);
    --warn-border: rgba(255,214,10,.4);
    --danger: #ff6961;
    --danger-soft: rgba(255,69,58,.16);
    --shadow-card: 0 1px 2px rgba(0,0,0,.3);
    --shadow-pop: 0 12px 36px rgba(0,0,0,.55);
  }
:root[data-theme="dark"] .tag { color: var(--primary-text); }
:root[data-theme="dark"] .segment-head, details summary, .upload { color: var(--primary-text); }
:root[data-theme="dark"] .usage-grid b, fieldset.card label b { color: var(--primary-text); }
:root[data-theme="dark"] button.on, button.primary { color: #fff; }
:root[data-theme="dark"] header.topnav button.on { color: var(--primary-text); }
:root[data-theme="dark"] .steps li.cur { color: var(--primary-text); }
:root[data-theme="dark"] .steps li.cur .dot { color: #fff; }

/* ============================================================
   Apple HIG 完善层：材质 / 分组列表 / iOS 控件 / 大标题 / 动效
   ============================================================ */
:root {
  --separator: rgba(60,60,67,.14);
  --material: rgba(249,249,251,.92);  /* 压在深色照片上文字仍可读 */
  --green: #34c759;
  --orange: #ff9500;
  --red: #ff3b30;
}
body { font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text",
    "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  letter-spacing: -.01em; }
h1 { font-size: 34px; font-weight: 700; letter-spacing: -.02em; }
h3 { font-size: 20px; font-weight: 600; letter-spacing: -.015em; }
h4 { font-size: 17px; font-weight: 600; letter-spacing: -.01em; }
.large-title { font-size: 34px; font-weight: 700; letter-spacing: -.02em;
  margin: 10px 2px 2px; line-height: 1.2; }
.large-sub { margin: 2px 2px 10px; font-size: 14px; }
.section-head { font-size: 20px; margin: 26px 2px 8px; }
.muted { letter-spacing: 0; }

/* ---------- 毛玻璃材质：强模糊+高不透明度，滚过只见色块不见字形；
   不支持 backdrop-filter 时回退 --sticky-bg 不透明实色 ---------- */
header.topnav, .home-tools, .task-head, .stepbar {
  background: var(--sticky-bg); border-color: var(--separator); }
@supports ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
  header.topnav, .home-tools, .task-head, .stepbar, .playbar,
  .toast, .toast-err, .loading-box, .reading-sheet, .play-sheet {
    background: var(--material);
    -webkit-backdrop-filter: saturate(180%) blur(20px);
    backdrop-filter: saturate(180%) blur(20px); }
}
header.topnav button { color: var(--primary-text); font-size: 16px; }
header.topnav button.on { background: var(--primary-soft);
  color: var(--primary-text); font-weight: 600; }
.task-head .taskbar > button { border-color: transparent;
  background: transparent; color: var(--primary-text); font-size: 16px;
  padding: 8px 6px; }
.task-head .taskbar > button.danger { color: var(--danger); }
.task-head input.title { border-radius: 10px; }
.step-prev { border-color: transparent; background: transparent;
  color: var(--primary-text); font-size: 16px; }

/* ---------- 按钮 / 输入：iOS 填充式次按钮、填充蓝主按钮 ---------- */
button { border-color: transparent; background: var(--surface-2);
  color: var(--primary-text); border-radius: 12px; letter-spacing: -.01em;
  transition: opacity .15s, transform .1s, background .15s; }
button:active:not(:disabled) { opacity: .65; transform: scale(.98);
  background: var(--surface-2); }
button.primary { background: var(--primary); color: #fff; box-shadow: none;
  font-weight: 600; }
button.primary:active:not(:disabled) { background: var(--primary-press);
  opacity: 1; }
button.on { background: var(--primary); color: #fff; }
button.danger { color: var(--danger); background: var(--surface-2); }
button.danger:active:not(:disabled) { background: var(--danger-soft); }
input, select { border-color: transparent; background: var(--surface-2);
  border-radius: 12px; }
input:focus, select:focus { background: var(--surface);
  border-color: var(--primary-text); }
.home-tools input { border-radius: 12px; }
.brand-mark { border-radius: 16px; box-shadow: none;
  background: linear-gradient(180deg, var(--primary-press), var(--primary)); }
.login { box-shadow: none; border: 0; }
.login input { background: var(--surface-2); }

/* ---------- inset grouped 分组列表 ---------- */
.grouped { background: var(--surface); border-radius: 14px;
  overflow: hidden; margin: 12px 0; }
.grouped .card { margin: 0; border: 0; border-radius: 0;
  box-shadow: none; padding: 14px 16px; position: relative;
  min-height: 52px; }
.grouped .card::after { content: ""; position: absolute; left: 16px;
  right: 0; bottom: 0; height: 1px; background: var(--separator);
  transform: scaleY(.5); transform-origin: bottom; }
.grouped .card:last-child::after { display: none; }
.grouped .task-card:active { background: var(--surface-2); }
.card.row.wrap > span { min-width: 0; overflow-wrap: anywhere; }
.chevron { font-size: 20px; color: var(--text-3); line-height: 1; }
.card { border: 0; border-radius: 14px; }
.word { border: 0; border-radius: 14px; padding: 10px 12px; }
.photo { border: 0; border-radius: 14px; }
.empty { border: 0; background: transparent; }
.alert { border: 0; border-radius: 14px; }
.segment-head { background: transparent; color: var(--text-2);
  font-size: 13px; font-weight: 600; letter-spacing: .02em;
  padding: 14px 4px 4px; margin: 10px 0 2px; }
.usage-grid b { color: var(--text); font-size: 22px; font-weight: 600; }
.usage-grid > div { border-radius: 12px; }

/* 设置分组：iOS 设置式行，左缩进细分隔线，右侧灰色数值 */
fieldset.grouped-settings { padding: 6px 0; }
fieldset.grouped-settings > .row.wrap { margin: 0; padding: 12px 16px;
  position: relative; }
fieldset.grouped-settings > label { margin: 0; padding: 13px 16px;
  position: relative; min-height: 52px; }
fieldset.grouped-settings > .row.wrap::after,
fieldset.grouped-settings > label::after { content: ""; position: absolute;
  left: 16px; right: 0; bottom: 0; height: 1px;
  background: var(--separator); transform: scaleY(.5);
  transform-origin: bottom; }
fieldset.grouped-settings > p.muted { margin: 0; padding: 12px 16px 8px; }
fieldset.card label b { float: right; color: var(--text-2);
  font-weight: 400; }
fieldset.card .row.wrap button { background: var(--surface-2);
  color: var(--text); }
fieldset.card .row.wrap button.on { background: var(--primary); color: #fff; }
.shuffle-box { border: 0; background: var(--surface-2); border-radius: 14px; }
.shuffle-box label { min-height: 52px; font-weight: 400; }
.summary ul { list-style: none; padding-left: 0; }
.summary li { padding: 7px 0; border-bottom: 1px solid var(--separator); }
.summary li:last-child { border-bottom: 0; }

/* ---------- iOS 开关（绿色滑钮） ---------- */
input[type=checkbox].switch { -webkit-appearance: none; appearance: none;
  width: 51px; height: 31px; min-height: 0; border-radius: 999px;
  background: var(--surface-3); position: relative; cursor: pointer;
  vertical-align: -9px; margin: 0 8px 0 0; flex: 0 0 auto;
  transition: background .2s; box-shadow: none; border: 0; }
input[type=checkbox].switch::after { content: ""; position: absolute;
  top: 2px; left: 2px; width: 27px; height: 27px; border-radius: 50%;
  background: #fff; box-shadow: 0 2px 6px rgba(0,0,0,.25);
  transition: transform .2s; }
input[type=checkbox].switch:checked { background: var(--primary); }
input[type=checkbox].switch:checked::after { transform: translateX(20px); }
input[type=checkbox].switch:disabled { opacity: .45; }
/* 词语勾选：iOS 圆形选择钮 */
.check-hit input[type=checkbox] { -webkit-appearance: none;
  appearance: none; width: 24px; height: 24px; border-radius: 50%;
  border: 1.5px solid var(--text-2); background: transparent;
  position: relative; cursor: pointer; box-shadow: none; }
.check-hit input[type=checkbox]:checked { background: var(--primary);
  border-color: var(--primary); }
.check-hit input[type=checkbox]:checked::after { content: "✓";
  position: absolute; inset: 0; color: #fff; font-size: 15px;
  font-weight: 700; display: flex; align-items: center;
  justify-content: center; }

/* ---------- iOS 滑杆 ---------- */
input[type=range] { -webkit-appearance: none; appearance: none;
  background: transparent; accent-color: var(--primary-text); }
input[type=range]::-webkit-slider-runnable-track { height: 4px;
  border-radius: 2px; background: var(--surface-3); }
input[type=range]::-webkit-slider-thumb { -webkit-appearance: none;
  width: 28px; height: 28px; margin-top: -12px; border-radius: 50%;
  background: #fff; border: .5px solid rgba(0,0,0,.08);
  box-shadow: 0 2px 8px rgba(0,0,0,.22); }
input[type=range]::-moz-range-track { height: 4px; border-radius: 2px;
  background: var(--surface-3); }
input[type=range]::-moz-range-thumb { width: 27px; height: 27px;
  border-radius: 50%; background: #fff;
  border: .5px solid rgba(0,0,0,.08);
  box-shadow: 0 2px 8px rgba(0,0,0,.22); }
.seek::-webkit-slider-runnable-track { background: var(--surface-3); }

/* ---------- segmented control ---------- */
.segmented { display: inline-flex; flex: 1 1 300px; max-width: 100%;
  background: var(--surface-2); border-radius: 10px; padding: 2px;
  gap: 2px; }
.segmented button { flex: 1 1 0; min-height: 44px; padding: 8px 6px;
  font-size: 14px; border: 0; border-radius: 8px; background: transparent;
  color: var(--text); }
.segmented button.on { background: var(--surface); color: var(--text);
  font-weight: 600; box-shadow: 0 1px 4px rgba(0,0,0,.14); }
.rate-row .segmented { flex: 0 1 auto; }
.rate-row .segmented button { min-width: 58px; }
.wl-toggle.segmented { flex: 1 1 auto; }
.wl-toggle button { flex: 1 1 0; }
.seg-row button, .rate-row button { border-radius: 999px; }
.rate-row .segmented button { border-radius: 8px; }

/* ---------- 步骤条 / 状态：系统色 ---------- */
.steps li.done { color: var(--ok); }
.steps li.done::before, .steps li.cur::before { background: var(--green); }
.steps li.cur .dot { box-shadow: 0 0 0 4px var(--primary-soft); }
.char.poly { border-radius: 10px; }
.upload { border-color: var(--primary-text); border-width: 1.5px; }

/* ---------- 弹窗 / action sheet / toast 系统横幅 ---------- */
.sheet-mask { background: rgba(0,0,0,.4); }
.sheet { background: var(--bg); border-radius: 20px;
  width: calc(100% - 16px); margin: 0 8px calc(8px + env(safe-area-inset-bottom));
  padding-bottom: 16px; animation: sheet-up .25s ease-out; }
.sheet-btn { background: var(--surface); color: var(--primary-text);
  border-radius: 14px; }
.sheet-btn.primary { background: var(--primary); color: #fff; }
.sheet-btn.danger { background: var(--surface); color: var(--danger); }
.sheet-cancel { background: var(--surface); color: var(--primary-text);
  font-weight: 600; }
.sheet input[type=password] { background: var(--surface); }
.sheet-share { border: 0; background: var(--surface); border-radius: 14px; }
.wl-list { border: 0; background: var(--surface); border-radius: 14px; }
.wl-row { border-bottom-color: var(--separator); }
.toast, .toast-err { border-radius: 16px; padding: 13px 16px;
  color: var(--text); font-size: 15px; font-weight: 500;
  border: .5px solid var(--separator);
  animation: toast-down .25s ease-out; }
.toast { background: var(--material); }
.toast-err { color: var(--danger); background: var(--material); }
.playbar { border: 0; border-radius: 20px;
  animation: sheet-up .25s ease-out; }
.reading-sheet { border: 0; border-radius: 20px; }
.loading-box { border-radius: 20px; }
.spinner { border-color: var(--surface-3);
  border-top-color: var(--text-2); border-width: 4px; }

/* ---------- 动效：轻量过渡 ---------- */
@keyframes sheet-up { from { transform: translateY(24px); opacity: .4; }
  to { transform: none; opacity: 1; } }
@keyframes toast-down { from { transform: translateY(-16px); opacity: 0; }
  to { transform: none; opacity: 1; } }
@keyframes fade-in { from { opacity: 0; } to { opacity: 1; } }
section { animation: fade-in .2s ease-out; }
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation-duration: .01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: .01ms !important; }
  .spinner { animation-duration: .8s !important;
    animation-iteration-count: infinite !important; }
}

/* ---------- 深色：iOS 深色材质与控件 ---------- */
:root[data-theme="dark"] {
    --separator: rgba(84,84,88,.45);
    --material: rgba(28,28,30,.9);  /* 压在白色照片上文字仍可读 */
    --green: #30d158;
    --orange: #ff9f0a;
    --red: #ff453a;
  }
:root[data-theme="dark"] .segmented button.on { background: var(--surface-3); }
:root[data-theme="dark"] .sheet { background: #1c1c1e; }
:root[data-theme="dark"] .sheet-btn, :root[data-theme="dark"] .sheet-cancel,
:root[data-theme="dark"] .sheet-share, :root[data-theme="dark"] .wl-list { background: #2c2c2e; }
:root[data-theme="dark"] .sheet-btn.primary { background: var(--primary); }
:root[data-theme="dark"] .sheet input[type=password] { background: #2c2c2e; }
:root[data-theme="dark"] .brand-mark { background: linear-gradient(180deg, var(--primary-press), var(--primary)); }

/* ============================================================
   主题：data-theme（有效外观）+ data-accent（主题色）
   主题色只覆盖 --primary 一组变量，主按钮/选中/开关/链接自动联动；
   多音字暖橙 --accent 与语义色不随主题色变，避免混淆。
   ============================================================ */
:root[data-theme="light"] { color-scheme: light; }
:root[data-theme="dark"] { color-scheme: dark; }
:root[data-accent="teal"] {
  --primary: #0e7c86; --primary-text: #0b6e77; --primary-press: #095a63;
  --primary-soft: rgba(14,124,134,.12); }
:root[data-theme="dark"][data-accent="teal"] {
  --primary: #0f766e; --primary-text: #14b8a6; --primary-press: #0b6e63;
  --primary-soft: rgba(20,184,166,.18); }
:root[data-accent="orange"] {
  --primary: #b85a00; --primary-text: #9c4a00; --primary-press: #8f4500;
  --primary-soft: rgba(184,90,0,.12); }
:root[data-theme="dark"][data-accent="orange"] {
  --primary: #b85a00; --primary-text: #f08c00; --primary-press: #9c4a00;
  --primary-soft: rgba(240,140,0,.18); }
:root[data-accent="violet"] {
  --primary: #8e44c8; --primary-text: #7f3ab5; --primary-press: #7436a8;
  --primary-soft: rgba(142,68,200,.12); }
:root[data-theme="dark"][data-accent="violet"] {
  --primary: #8e44c8; --primary-text: #c77dff; --primary-press: #7436a8;
  --primary-soft: rgba(199,125,255,.18); }

/* 主题抽屉 */
.theme-label { font-size: 13px; font-weight: 600; color: var(--text-2);
  margin: 16px 4px 8px; }
.theme-seg { display: flex; width: 100%; flex: none; }
.theme-accents { background: var(--surface); border-radius: 14px;
  overflow: hidden; }
:root[data-theme="dark"] .theme-accents { background: #2c2c2e; }
.theme-row { display: flex; align-items: center; gap: 12px; width: 100%;
  min-height: 52px; padding: 10px 16px; border-radius: 0;
  background: transparent; color: var(--text); font-size: 16px;
  position: relative; text-align: left; }
.theme-row::after { content: ""; position: absolute; left: 52px; right: 0;
  bottom: 0; height: 1px; background: var(--separator);
  transform: scaleY(.5); transform-origin: bottom; }
.theme-row:last-child::after { display: none; }
.theme-row:active:not(:disabled) { background: var(--surface-2); opacity: 1; }
.accent-dot { width: 24px; height: 24px; border-radius: 50%;
  flex: 0 0 auto; box-shadow: inset 0 0 0 .5px rgba(0,0,0,.12); }
.theme-check { color: var(--primary-text); font-weight: 700; font-size: 17px; }
</style>
