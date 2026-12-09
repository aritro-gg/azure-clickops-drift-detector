const rows = [...document.querySelectorAll('.event-row')];
const searchInput = document.querySelector('#search');
const filterButtons = [...document.querySelectorAll('[data-filter]')];
let activeFilter = 'all';

function applyFilters() {
  const query = searchInput.value.trim().toLowerCase();
  for (const row of rows) {
    const matchesSearch = row.dataset.search.includes(query);
    const matchesFilter = activeFilter === 'all'
      || (activeFilter === 'out_of_band' && row.dataset.actorClass === 'out_of_band')
      || (activeFilter === 'billing' && row.dataset.billing === 'true');
    row.hidden = !(matchesSearch && matchesFilter);
  }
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
  if (!window.confirm('Clear all drift logs? This cannot be undone. Baselines will not be changed.')) return;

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

for (const button of document.querySelectorAll('.status-button:not(.status-resolved)')) {
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      const response = await fetch(`/api/alerts/${encodeURIComponent(button.dataset.eventId)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: 'resolved' }),
      });
      if (!response.ok) throw new Error('Could not update alert status');
      button.textContent = 'Resolved';
      button.classList.add('status-resolved');
    } catch (error) {
      button.disabled = false;
      window.alert(error.message);
    }
  });
}

window.setTimeout(() => window.location.reload(), 30000);
