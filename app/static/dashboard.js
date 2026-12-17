const rows = [...document.querySelectorAll('.event-row')];
const searchInput = document.querySelector('#search');
const filterButtons = [...document.querySelectorAll('[data-filter]')];
const themeToggle = document.querySelector('#theme-toggle');
let activeFilter = 'all';

function setTheme(theme) {
  const isDark = theme === 'dark';
  document.documentElement.dataset.theme = isDark ? 'dark' : 'light';
  themeToggle.setAttribute('aria-pressed', String(isDark));
  themeToggle.textContent = isDark ? 'Light mode' : 'Dark mode';
}

setTheme(localStorage.getItem('drift-theme') === 'dark' ? 'dark' : 'light');
themeToggle.addEventListener('click', () => {
  const theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  setTheme(theme);
  localStorage.setItem('drift-theme', theme);
});

function applyFilters() {
  const query = searchInput.value.trim().toLowerCase();
  for (const row of rows) {
    const matchesSearch = row.dataset.search.includes(query);
    const matchesFilter = activeFilter === 'all'
      || (activeFilter === 'drift' && row.dataset.drift === 'drift' && row.dataset.actorClass === 'out_of_band')
      || (activeFilter === 'iac' && row.dataset.actorClass === 'approved_iac')
      || (activeFilter === 'non_iac' && row.dataset.actorClass === 'out_of_band');
    row.hidden = !(matchesSearch && matchesFilter);
    const detailsRow = row.nextElementSibling;
    const details = row.querySelector('.event-details');
    detailsRow.hidden = row.hidden || !details.open;
  }
}

for (const details of document.querySelectorAll('.event-details')) {
  details.addEventListener('toggle', () => {
    const eventRow = details.closest('.event-row');
    const detailsRow = eventRow.nextElementSibling;
    detailsRow.hidden = eventRow.hidden || !details.open;
  });
}

for (const time of document.querySelectorAll('.time-cell time[datetime]')) {
  const date = new Date(time.dateTime);
  if (Number.isNaN(date.getTime())) continue;
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date);
  const local = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  time.textContent = `${local.year}-${local.month}-${local.day} ${local.hour}:${local.minute}:${local.second} (IST)`;
  time.title = 'India Standard Time (UTC+05:30)';
}

searchInput.addEventListener('input', applyFilters);
for (const button of filterButtons) {
  button.addEventListener('click', () => {
    activeFilter = button.dataset.filter;
    for (const item of filterButtons) item.classList.toggle('selected', item === button);
    applyFilters();
  });
}

document.querySelector('#refresh').addEventListener('click', () => window.location.reload());
document.querySelector('#clear-logs').addEventListener('click', async (event) => {
  if (!window.confirm('Clear all recorded activity? This cannot be undone. Baselines will not change.')) return;

  const button = event.currentTarget;
  button.disabled = true;
  try {
    const response = await fetch('/api/alerts', { method: 'DELETE' });
    if (!response.ok) throw new Error('Could not clear drift logs');
    window.location.reload();
  } catch (error) {
    button.disabled = false;
    window.alert(error.message);
  }
});

window.setTimeout(() => window.location.reload(), 30000);
