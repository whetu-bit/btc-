const statusBadge = document.getElementById('status-badge');
const kvStatus = document.getElementById('kv-status');
const kvUptime = document.getElementById('kv-uptime');
const kvDb = document.getElementById('kv-db');
const kvSchema = document.getElementById('kv-schema');
const btnRefresh = document.getElementById('btn-refresh');

function fmtUptime(seconds) {
  if (typeof seconds !== 'number') return '—';
  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return `${h}h ${m}m ${sec}s`;
}

async function refreshHealth() {
  statusBadge.textContent = '检查中…';
  statusBadge.className = 'status';
  try {
    const resp = await fetch('/health', { cache: 'no-store' });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const ok = data.status === 'ok' && data.database?.ok;
    statusBadge.textContent = ok ? '运行正常' : '降级';
    statusBadge.className = ok ? 'status ok' : 'status bad';
    kvStatus.textContent = data.status;
    kvUptime.textContent = fmtUptime(data.uptime_seconds);
    kvDb.textContent = data.database?.path ?? '—';
    kvSchema.textContent = data.database?.schema_version ?? '—';
  } catch (err) {
    statusBadge.textContent = '连接失败';
    statusBadge.className = 'status bad';
    kvStatus.textContent = String(err);
    kvUptime.textContent = '—';
    kvDb.textContent = '—';
    kvSchema.textContent = '—';
  }
}

btnRefresh.addEventListener('click', refreshHealth);
refreshHealth();
setInterval(refreshHealth, 30000);