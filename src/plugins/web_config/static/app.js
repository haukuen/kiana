/*
 * kiana 配置页。后端接口见 routes.py：
 *   GET  /meta            是否需要登录
 *   GET  /state           层、插件、字段、生效值（密钥已换成占位符）
 *   PATCH /config         {set, unset}，校验通过才写入覆盖层
 *   GET/PUT/DELETE /directory  openid 名录与备注
 *
 * 密钥字段的值要么是空串（未设置），要么是 "__secret__:<位置>" 占位符。占位符原样提交表示
 * 不改，提交空串表示清空。
 */
(() => {
  "use strict";

  const { createApp, ref, reactive, computed, onMounted } = Vue;
  const { ElMessage, ElMessageBox } = ElementPlus;

  const API = "/web_config/api";
  const TOKEN_KEY = "kiana-web-config-token";
  const SECRET = "__secret__:";
  const DIRECTORY_PAGE = "__directory";

  const LAYER_COLORS = {
    default: "var(--layer-default)",
    base: "var(--layer-base)",
    local: "var(--layer-local)",
    override: "var(--layer-override)",
    env: "var(--layer-env)",
  };
  const SOURCE_LABELS = {
    default: "代码默认值",
    base: ".env.prod",
    local: ".env",
    override: "管理页覆盖",
    env: "环境变量",
  };

  class AuthError extends Error {}

  async function api(method, path, body) {
    const headers = { Accept: "application/json" };
    const token = sessionStorage.getItem(TOKEN_KEY);
    if (token) headers.Authorization = `Bearer ${token}`;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const resp = await fetch(API + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (resp.status === 401) throw new AuthError("需要登录");
    const data = await resp.json().catch(() => null);
    if (!resp.ok) {
      const err = new Error(typeof data?.detail === "string" ? data.detail : `请求失败（${resp.status}）`);
      err.status = resp.status;
      err.detail = data?.detail;
      throw err;
    }
    return data;
  }

  const clone = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)));
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const isSecretToken = (v) => typeof v === "string" && v.startsWith(SECRET);

  function emptyValue(spec) {
    switch (spec.type) {
      case "bool": return false;
      case "int": case "float": return spec.min ?? 0;
      case "list_string": case "list_object": return [];
      case "object": return newObject(spec.subfields);
      case "json": return {};
      case "enum": return spec.options?.[0] ?? "";
      default: return "";
    }
  }

  function newObject(subfields) {
    const obj = {};
    for (const sub of subfields || []) obj[sub.key] = clone(sub.default ?? emptyValue(sub));
    return obj;
  }

  function directoryLabel(entry) {
    return entry.note || entry.name || `${entry.openid.slice(0, 8)}…`;
  }

  // ── 密钥输入：已设置时不显示内容，只能更换或清空 ─────────────

  const SecretInput = {
    props: { modelValue: { type: String, default: "" }, disabled: Boolean },
    emits: ["update:modelValue"],
    setup(props, { emit }) {
      const original = props.modelValue;
      const editing = ref(!isSecretToken(props.modelValue));
      const startEdit = () => { editing.value = true; emit("update:modelValue", ""); };
      const cancel = () => { editing.value = false; emit("update:modelValue", original); };
      return { editing, startEdit, cancel, isSet: computed(() => isSecretToken(props.modelValue)), hasOriginal: isSecretToken(original) };
    },
    template: `
      <div v-if="isSet && !editing" class="field-actions" style="margin-top:0;align-items:center">
        <span class="tag src" style="--src: var(--layer-local)">已设置</span>
        <button class="linkish" type="button" :disabled="disabled" @click="startEdit">更换</button>
      </div>
      <div v-else>
        <el-input :model-value="modelValue" type="password" show-password autocomplete="new-password"
          :disabled="disabled" placeholder="未设置" @update:model-value="$emit('update:modelValue', $event)" />
        <div v-if="hasOriginal" class="field-actions">
          <button class="linkish" type="button" @click="cancel">保留原来的值</button>
          <span style="color:var(--muted)">留空保存即清空</span>
        </div>
      </div>`,
  };

  // ── openid 多选：从名录里选，也能直接粘贴 ────────────────────

  const OpenidSelect = {
    props: { modelValue: { type: Array, default: () => [] }, kind: String, directory: Object, disabled: Boolean },
    emits: ["update:modelValue"],
    setup(props) {
      const options = computed(() => {
        const entries = props.directory?.[props.kind] || [];
        const known = new Set(entries.map((e) => e.openid));
        const extra = (props.modelValue || []).filter((v) => !known.has(v)).map((openid) => ({ openid }));
        return [...entries, ...extra];
      });
      return { options, directoryLabel };
    },
    template: `
      <el-select :model-value="modelValue" multiple filterable allow-create default-first-option
        :reserve-keyword="false" :disabled="disabled" style="width:100%"
        :placeholder="kind === 'group' ? '选择群，或粘贴群 openid' : '选择用户，或粘贴用户 openid'"
        @update:model-value="$emit('update:modelValue', $event)">
        <el-option v-for="e in options" :key="e.openid" :value="e.openid"
          :label="e.note || e.name ? directoryLabel(e) : e.openid">
          <div class="openid-option">
            <span class="who">{{ e.note || e.name || '未命名' }}</span>
            <code>{{ e.openid.slice(0, 12) }}…</code>
          </div>
        </el-option>
      </el-select>`,
  };

  // ── 按字段类型渲染的编辑器（对象与列表递归） ────────────────

  const ValueEditor = {
    name: "ValueEditor",
    components: { SecretInput, OpenidSelect },
    props: { spec: Object, modelValue: null, directory: Object, disabled: Boolean },
    emits: ["update:modelValue"],
    setup(props, { emit }) {
      const jsonText = ref(JSON.stringify(props.modelValue ?? {}, null, 2));
      const jsonError = ref("");
      const update = (v) => emit("update:modelValue", v);
      const onJson = (text) => {
        jsonText.value = text;
        try { update(JSON.parse(text)); jsonError.value = ""; }
        catch { jsonError.value = "不是合法的 JSON，修正前不会保存"; update(undefined); }
      };
      const setItem = (i, v) => { const list = clone(props.modelValue || []); list[i] = v; update(list); };
      const removeItem = (i) => { const list = clone(props.modelValue || []); list.splice(i, 1); update(list); };
      const addItem = () => update([...(clone(props.modelValue) || []), newObject(props.spec.subfields)]);
      const setSub = (key, v) => update({ ...(props.modelValue || {}), [key]: v });
      const itemTitle = (item, i) => item?.id || item?.app_id || `#${i + 1}`;
      return { jsonText, jsonError, update, onJson, setItem, removeItem, addItem, setSub, itemTitle };
    },
    template: `
      <el-switch v-if="spec.type === 'bool'" :model-value="!!modelValue" :disabled="disabled" @update:model-value="update" />

      <el-input-number v-else-if="spec.type === 'int' || spec.type === 'float'" :model-value="modelValue"
        :min="spec.min ?? -Infinity" :max="spec.max ?? Infinity" :step="spec.type === 'float' ? 0.5 : 1"
        :precision="spec.type === 'int' ? 0 : undefined" controls-position="right" :disabled="disabled"
        @update:model-value="update" />

      <el-select v-else-if="spec.type === 'enum'" :model-value="modelValue" :disabled="disabled" style="width:240px"
        @update:model-value="update">
        <el-option v-for="o in spec.options" :key="o" :label="o" :value="o" />
      </el-select>

      <secret-input v-else-if="spec.type === 'string' && spec.secret" :model-value="modelValue ?? ''"
        :disabled="disabled" @update:model-value="update" />

      <el-input v-else-if="spec.type === 'string'" :model-value="modelValue ?? ''" :disabled="disabled"
        :placeholder="spec.required ? '必填' : ''" @update:model-value="update" />

      <openid-select v-else-if="spec.type === 'list_string' && spec.openid" :model-value="modelValue || []"
        :kind="spec.openid" :directory="directory" :disabled="disabled" @update:model-value="update" />

      <el-select v-else-if="spec.type === 'list_string'" :model-value="modelValue || []" multiple filterable
        allow-create default-first-option :reserve-keyword="false" :disabled="disabled" style="width:100%"
        placeholder="输入后回车添加" @update:model-value="update" />

      <div v-else-if="spec.type === 'list_object'" class="obj-list">
        <div v-for="(item, i) in modelValue || []" :key="i" class="obj-item">
          <div class="obj-item-head">
            <b>{{ itemTitle(item, i) }}</b>
            <button class="linkish" type="button" :disabled="disabled" @click="removeItem(i)">删除</button>
          </div>
          <value-editor :spec="{ type: 'object', subfields: spec.subfields }" :model-value="item"
            :directory="directory" :disabled="disabled" @update:model-value="setItem(i, $event)" />
        </div>
        <div><el-button size="small" :disabled="disabled" @click="addItem">添加一项</el-button></div>
      </div>

      <div v-else-if="spec.type === 'object'">
        <div v-for="sub in spec.subfields" :key="sub.key" class="sub-field">
          <label>{{ sub.description || sub.key }}<code>{{ sub.key }}</code></label>
          <value-editor :spec="sub" :model-value="(modelValue || {})[sub.key]" :directory="directory"
            :disabled="disabled" @update:model-value="setSub(sub.key, $event)" />
        </div>
      </div>

      <div v-else class="json-input">
        <el-input type="textarea" :autosize="{ minRows: 3, maxRows: 16 }" :model-value="jsonText"
          :disabled="disabled" @update:model-value="onJson" />
        <div v-if="jsonError" class="field-error">{{ jsonError }}</div>
      </div>`,
  };

  // ── 一行配置项 ─────────────────────────────────────────────

  const FieldRow = {
    components: { ValueEditor },
    props: {
      field: Object, value: null, dirty: Boolean, unsetting: Boolean, error: String,
      directory: Object, readonly: Boolean,
    },
    emits: ["change", "unset", "revert"],
    setup(props) {
      const label = computed(() => props.field.description || props.field.key);
      const srcColor = computed(() => LAYER_COLORS[props.field.source] || LAYER_COLORS.default);
      return { label, srcColor, SOURCE_LABELS };
    },
    template: `
      <div class="field" :class="{ dirty, pending: field.pending_restart && !dirty }" :style="{ '--src': srcColor }">
        <div>
          <div class="field-label">{{ label }}</div>
          <div class="field-key">{{ field.key }}</div>
          <div class="field-meta">
            <span class="tag src">{{ SOURCE_LABELS[field.source] || field.source }}</span>
            <span v-if="dirty && unsetting" class="tag dirty">保存后恢复为下层的值</span>
            <span v-else-if="dirty" class="tag dirty">未保存</span>
            <span v-else-if="field.pending_restart" class="tag pending">已保存，重启后生效</span>
            <span v-if="field.env_locked" class="tag locked">由环境变量设置</span>
            <span v-for="p in field.shared_with" :key="p" class="tag">与 {{ p }} 共用</span>
          </div>
        </div>
        <div class="field-control">
          <value-editor :key="field.key + (dirty ? ':d' : ':c')" :spec="field" :model-value="value"
            :directory="directory" :disabled="readonly || field.env_locked || unsetting"
            @update:model-value="$emit('change', $event)" />
          <div v-if="error" class="field-error">{{ error }}</div>
          <div class="field-actions">
            <button v-if="dirty" class="linkish" type="button" @click="$emit('revert')">撤销修改</button>
            <button v-else-if="field.overridden && !readonly && !field.env_locked" class="linkish" type="button"
              @click="$emit('unset')">删除覆盖，恢复为下层的值</button>
          </div>
        </div>
      </div>`,
  };

  // ── openid 名录 ────────────────────────────────────────────

  const DirectoryPage = {
    props: { directory: Object },
    emits: ["reload"],
    setup(props, { emit }) {
      const tab = ref("group");
      const fmt = (ts) => (ts ? new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false }) : "");
      // 输入过程直接改 row.note（否则 el-input 每次重渲染都会把 DOM 清回原值），
      // 失焦 / 回车（change）时才和已保存的值比较，不同才发请求；失败回滚到已保存的值。
      // savedNote 是加载名录时写进每行的服务端值（见 loadDirectory），输入过程不会动它。
      const saveNote = async (kind, row, note) => {
        if ((row.savedNote || "") === note) return;
        try {
          await api("PUT", `/directory/${kind}/${encodeURIComponent(row.openid)}`, { note });
          row.savedNote = note;
          ElMessage.success("备注已保存");
        } catch (e) {
          ElMessage.error(e.message);
          row.note = row.savedNote;
        }
      };
      const remove = async (kind, row) => {
        try {
          await ElMessageBox.confirm(`从名录里删除 ${directoryLabel(row)}？配置里已经填的 openid 不受影响。`, "删除记录", {
            confirmButtonText: "删除", cancelButtonText: "取消", type: "warning",
          });
        } catch { return; }
        await api("DELETE", `/directory/${kind}/${encodeURIComponent(row.openid)}`);
        emit("reload");
      };
      const copy = async (text) => {
        try { await navigator.clipboard.writeText(text); ElMessage.success("已复制"); }
        catch { ElMessage.warning("浏览器不允许复制，请手动选中"); }
      };
      return { tab, fmt, saveNote, remove, copy };
    },
    template: `
      <div class="plugin-head">
        <h1>openid 名录</h1>
        <p>机器人收到消息时自动记下群和用户。QQ 官方只给 openid、拿不到群名，给群写个备注，选白名单时就认得出来。</p>
      </div>
      <el-tabs v-model="tab">
        <el-tab-pane v-for="kind in ['group', 'user']" :key="kind" :name="kind"
          :label="(kind === 'group' ? '群' : '用户') + '（' + (directory[kind] || []).length + '）'">
          <div v-if="!(directory[kind] || []).length" class="dir-empty">
            还没有记录。在{{ kind === 'group' ? '群里 @机器人' : '私聊或群里给机器人' }}发一条消息，刷新后就会出现在这里。
          </div>
          <el-table v-else :data="directory[kind]" class="dir-table" size="small">
            <el-table-column label="备注" min-width="180">
              <template #default="{ row }">
                <!-- 必须回写 row.note：只监听 change 的话 el-input 每次重渲染都会把 DOM 清回原值 -->
                <el-input :model-value="row.note || ''" size="small" placeholder="写个备注"
                  @update:model-value="row.note = $event" @change="saveNote(kind, row, $event)" />
              </template>
            </el-table-column>
            <el-table-column v-if="kind === 'user'" prop="name" label="昵称" min-width="110" />
            <el-table-column label="openid" min-width="270">
              <template #default="{ row }">
                <code>{{ row.openid }}</code>
                <button class="linkish" type="button" style="margin-left:6px" @click="copy(row.openid)">复制</button>
              </template>
            </el-table-column>
            <el-table-column label="最近出现" width="160">
              <template #default="{ row }">{{ fmt(row.last_seen) }}</template>
            </el-table-column>
            <el-table-column width="70">
              <template #default="{ row }">
                <button class="linkish" type="button" @click="remove(kind, row)">删除</button>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>
      </el-tabs>`,
  };

  // ── 根组件 ─────────────────────────────────────────────────

  const App = {
    components: { FieldRow, DirectoryPage },
    setup() {
      const phase = ref("loading"); // loading | login | blocked | ready | failed
      const failure = ref("");
      const state = ref(null);
      const directory = ref({ group: [], user: [] });
      const current = ref("");
      const drafts = reactive({});
      const unsets = reactive({});
      const errors = reactive({});
      const general = ref([]);
      const saving = ref(false);
      const tokenInput = ref("");
      const loginError = ref("");

      const plugins = computed(() => state.value?.plugins || []);
      const plugin = computed(() => plugins.value.find((p) => p.id === current.value));
      const fieldByKey = computed(() => {
        const map = {};
        for (const p of plugins.value) for (const f of p.fields) map[f.key] = f;
        return map;
      });
      const dirtyKeys = computed(() => [...new Set([...Object.keys(drafts), ...Object.keys(unsets)])]);
      const writable = computed(() => !!state.value?.writable);

      const layerCounts = computed(() => {
        const counts = {};
        for (const p of plugins.value) for (const f of p.fields) counts[f.source] = (counts[f.source] || 0) + 1;
        return counts;
      });

      const pluginFlags = (p) => ({
        dirty: p.fields.some((f) => f.key in drafts || f.key in unsets),
        pending: p.fields.some((f) => f.pending_restart),
        error: !!p.error,
      });

      const valueOf = (field) => (field.key in drafts ? drafts[field.key] : field.value);

      function onChange(field, value) {
        delete errors[field.key];
        if (same(value, field.value)) delete drafts[field.key];
        else drafts[field.key] = value;
      }
      function onRevert(field) {
        delete drafts[field.key];
        delete unsets[field.key];
        delete errors[field.key];
      }
      function onUnset(key) {
        delete drafts[key];
        unsets[key] = true;
      }
      function discardAll() {
        for (const k of Object.keys(drafts)) delete drafts[k];
        for (const k of Object.keys(unsets)) delete unsets[k];
        for (const k of Object.keys(errors)) delete errors[k];
        general.value = [];
      }

      async function save() {
        const set = {};
        for (const [k, v] of Object.entries(drafts)) {
          if (v === undefined) { errors[k] = "值的格式不对，修正后再保存"; continue; }
          if (!(k in unsets)) set[k] = v;
        }
        if (Object.keys(errors).length) { ElMessage.error("有字段需要修正"); return; }
        saving.value = true;
        general.value = [];
        try {
          state.value = await api("PATCH", "/config", { set, unset: Object.keys(unsets) });
          discardAll();
          ElMessage.success("已保存，重启 bot 后生效");
        } catch (e) {
          if (e instanceof AuthError) return toLogin();
          const problems = e.detail?.problems;
          if (Array.isArray(problems)) {
            for (const p of problems) {
              if (p.key && fieldByKey.value[p.key]) errors[p.key] = p.message;
              else general.value.push(p.message);
            }
            ElMessage.error("没有保存：有配置项校验不通过");
          } else {
            ElMessage.error(e.message);
          }
        } finally {
          saving.value = false;
        }
      }

      async function loadDirectory() {
        const data = await api("GET", "/directory");
        // 每行记下服务端当前的备注，供保存时判断"有没有改"（row.note 本身会被输入过程改掉）
        for (const list of Object.values(data)) for (const row of list) row.savedNote = row.note || "";
        directory.value = data;
      }

      async function loadAll() {
        try {
          const [s] = await Promise.all([api("GET", "/state"), loadDirectory()]);
          state.value = s;
          if (!current.value || (current.value !== DIRECTORY_PAGE && !s.plugins.some((p) => p.id === current.value))) {
            current.value = s.plugins.find((p) => p.id !== "_core")?.id || s.plugins[0]?.id || DIRECTORY_PAGE;
          }
          phase.value = "ready";
        } catch (e) {
          if (e instanceof AuthError) return toLogin();
          if (e.status === 403) { failure.value = e.message; phase.value = "blocked"; return; }
          failure.value = e.message;
          phase.value = "failed";
        }
      }

      function toLogin() {
        sessionStorage.removeItem(TOKEN_KEY);
        phase.value = "login";
      }

      async function login() {
        if (!tokenInput.value) return;
        sessionStorage.setItem(TOKEN_KEY, tokenInput.value);
        loginError.value = "";
        try {
          await api("GET", "/state");
          tokenInput.value = "";
          await loadAll();
        } catch (e) {
          sessionStorage.removeItem(TOKEN_KEY);
          loginError.value = e instanceof AuthError ? "口令不对" : e.message;
        }
      }

      function logout() {
        sessionStorage.removeItem(TOKEN_KEY);
        location.reload();
      }

      function go(id) {
        current.value = id;
        window.scrollTo({ top: 0 });
      }

      onMounted(async () => {
        try {
          const meta = await api("GET", "/meta");
          if (meta.auth === "disabled") { phase.value = "blocked"; return; }
          if (meta.auth === "token" && !sessionStorage.getItem(TOKEN_KEY)) { phase.value = "login"; return; }
          await loadAll();
        } catch (e) {
          failure.value = e.message;
          phase.value = "failed";
        }
        window.addEventListener("beforeunload", (ev) => {
          if (dirtyKeys.value.length) { ev.preventDefault(); ev.returnValue = ""; }
        });
      });

      return {
        phase, failure, state, directory, current, drafts, unsets, errors, general, saving,
        tokenInput, loginError, plugins, plugin, dirtyKeys, writable, layerCounts,
        LAYER_COLORS, DIRECTORY_PAGE, sessionStorage,
        pluginFlags, valueOf, onChange, onRevert, onUnset, discardAll, save, loadDirectory,
        login, logout, go, hasToken: () => !!sessionStorage.getItem(TOKEN_KEY),
      };
    },
    template: `
      <div v-if="phase === 'loading'" class="blocked"><p>正在读取配置…</p></div>

      <div v-else-if="phase === 'login'" class="login">
        <form class="login-card" @submit.prevent="login">
          <h1>kiana 配置</h1>
          <p>输入 web_config_token。只保存在这个标签页里，关掉就要重新输入。</p>
          <el-input v-model="tokenInput" type="password" show-password placeholder="访问口令" autofocus />
          <div v-if="loginError" class="field-error">{{ loginError }}</div>
          <el-button type="primary" native-type="submit" style="margin-top:14px;width:100%">进入</el-button>
        </form>
      </div>

      <div v-else-if="phase === 'blocked'" class="blocked">
        <h1>管理页没有开放</h1>
        <p>bot 监听在对外地址（如 <code>HOST=0.0.0.0</code>），又没有配置访问口令，所以拒绝了所有请求。</p>
        <p>在 <code>.env</code> 里加一行 <code>web_config_token=一个足够长的随机串</code>，重启 bot 后用它登录。</p>
        <p v-if="failure" style="color:var(--muted)">{{ failure }}</p>
      </div>

      <div v-else-if="phase === 'failed'" class="blocked">
        <h1>读取配置失败</h1>
        <p>{{ failure }}</p>
        <el-button @click="location.reload()">重试</el-button>
      </div>

      <div v-else class="shell">
        <aside class="rail">
          <div class="brand"><b>kiana</b><span>配置</span></div>
          <div class="nav-group">
            <div class="nav-title">插件</div>
            <button v-for="p in plugins" :key="p.id" type="button" class="nav-item"
              :class="{ active: current === p.id }" @click="go(p.id)">
              <span>{{ p.name }} <small v-if="p.name !== p.id">{{ p.id }}</small></span>
              <span class="nav-badges">
                <i v-if="pluginFlags(p).error" class="dot error" title="配置有错误，插件无法加载"></i>
                <i v-if="pluginFlags(p).dirty" class="dot dirty" title="有未保存的修改"></i>
                <i v-else-if="pluginFlags(p).pending" class="dot pending" title="已保存，重启后生效"></i>
              </span>
            </button>
          </div>
          <div class="nav-group">
            <div class="nav-title">工具</div>
            <button type="button" class="nav-item" :class="{ active: current === DIRECTORY_PAGE }"
              @click="go(DIRECTORY_PAGE); loadDirectory()">
              <span>openid 名录</span>
              <small>{{ directory.group.length + directory.user.length }}</small>
            </button>
            <button v-if="hasToken()" type="button" class="nav-item" @click="logout"><span>退出登录</span></button>
          </div>
        </aside>

        <main class="main">
          <div class="stack" aria-label="配置来源，右边覆盖左边">
            <template v-for="(layer, i) in [{ name: 'default', label: '代码默认值', path: 'Config 类', exists: true }, ...state.layers]" :key="layer.name">
              <span v-if="i" class="stack-arrow">›</span>
              <div class="stack-layer" :class="{ missing: !layer.exists }" :style="{ '--c': LAYER_COLORS[layer.name] || 'var(--rule)' }">
                <div class="name">{{ layer.label }}</div>
                <div class="path" :title="layer.path">{{ layer.path }}</div>
                <div class="count">{{ layerCounts[layer.name] || 0 }} 项生效</div>
              </div>
            </template>
          </div>

          <div v-if="!writable" class="notice error">
            进程没有加载覆盖层文件，页面只读。用 <code>python bot.py</code> 或 <code>nb run</code> 启动才会加载。
          </div>
          <div v-if="state.pending_restart" class="notice">
            {{ state.pending_restart }} 项配置已保存但还没生效，重启 bot 后生效。
          </div>
          <div v-if="state.orphans.length && current !== DIRECTORY_PAGE" class="notice">
            覆盖层里有 {{ state.orphans.length }} 项没有插件在用：
            <template v-for="k in state.orphans" :key="k">
              <code>{{ k }}</code>
              <button v-if="!(k in unsets)" class="linkish" type="button" @click="onUnset(k)">删除</button>
              <span v-else class="tag dirty">保存后删除</span>
              &nbsp;
            </template>
          </div>
          <div v-for="(msg, i) in general" :key="i" class="notice error">{{ msg }}</div>

          <directory-page v-if="current === DIRECTORY_PAGE" :directory="directory" @reload="loadDirectory" />

          <template v-else-if="plugin">
            <div class="plugin-head">
              <h1>{{ plugin.name }}<code v-if="plugin.name !== plugin.id">{{ plugin.id }}</code></h1>
              <p>{{ plugin.description }}</p>
            </div>
            <div v-if="plugin.error" class="notice error">按当前配置，这个插件无法加载：{{ plugin.error }}</div>
            <div class="fields">
              <field-row v-for="f in plugin.fields" :key="f.key" :field="f" :value="valueOf(f)"
                :dirty="f.key in drafts || f.key in unsets" :unsetting="f.key in unsets" :error="errors[f.key]"
                :directory="directory" :readonly="!writable"
                @change="onChange(f, $event)" @revert="onRevert(f)" @unset="onUnset(f.key)" />
            </div>
          </template>
        </main>

        <div class="savebar" :class="{ show: dirtyKeys.length }" role="region" aria-label="保存修改">
          <span class="grow">{{ dirtyKeys.length }} 项修改未保存。保存后重启 bot 生效。</span>
          <el-button class="discard" text @click="discardAll">放弃修改</el-button>
          <el-button type="primary" :loading="saving" :disabled="!writable" @click="save">保存</el-button>
        </div>
      </div>`,
  };

  createApp(App)
    .use(ElementPlus, { locale: window.ElementPlusLocaleZhCn })
    .mount("#app");
})();
