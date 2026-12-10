const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, '..', '内装製品デイリーニュース.html'), 'utf8');
const elements = Object.fromEntries(['dateFrom', 'dateTo', 'dateBasis', 'searchInput', 'sortOrder', 'newsGrid', 'contentCategory', 'policySection', 'policyResults', 'policyPeriod', 'policyHighlightResults', 'policyLoadMoreBtn']
  .map(id => [id, {value: '', hidden: false, querySelectorAll: () => [], classList: {toggle() {}}}]));
const location = {pathname: '/exterior/', search: ''};
const history = {state: {}, pushState(state, title, url) {
  this.state = state;
  location.search = new URL(url, 'https://example.test').search;
}, replaceState(state, title, url) { this.pushState(state, title, url); }};
const noop = () => {};
const context = vm.createContext({
  window: {DAILYNEWS_CONFIG: {id: 'exterior'}, location, scrollY: 0, scrollTo: noop},
  document: {getElementById: id => elements[id], body: {classList: {toggle: noop}}}, location, history, URLSearchParams, setTimeout: noop,
  NEW_DATE_RANGE: {}, INITIAL_DATE_RANGE_OVERRIDES: {}, ONE_DAY_NEW_DATE_RANGE_OVERRIDES: {},
  NEW_DATE_RANGE_OVERRIDE: {start: '2026-09-17', end: '2026-09-17'},
  NEWS_DATA: [], activeCountries: new Set(['world']), activeTags: new Set(['all']),
  favoritesOnly: false, newOnly: false, visibleLimit: 30, insightsVisibleLimit: 1, rankingBackState: null,
  updateCountryChips: noop, updateTagChips: noop, updateFavoritesToggle: noop,
  updateFavoritesActionsVisibility: noop, scheduleRankingUpdate: noop, updateRankingVisibility: noop, setRankingBackVisibility: noop,
  COUNTRY_FLAGS: {policy:''}, POLICY_COVER: 'cover.webp', getNewsImageUrl: n => n.img || '', getDisplayImageUrl: s => s,
  URL, renderNewsActions: () => '', renderCommentSection: () => '',
  newsCategoryLabel: item => item.contentCategory || 'product', isFavorite: () => true,
});
vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'dailynews_exterior_tags.js'), 'utf8'), context);
vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'dailynews_policy.js'), 'utf8'), context);
for (const name of ['getTodayKey', 'getLatestDate', 'setNewDateRangeFromNews', 'getDateFilterBasis',
  'getNewsFilterDate', 'matchesNewsDateRange', 'isShowingDefaultNewRange', 'isNewContent',
  'isGloballyHidden', 'getNewCounts', 'applyFilters', 'restoreFilterStateFromURL', 'updateURL',
  'isNewsListItem', 'getNewsLookup', 'resolveNewsItem', 'renderPolicyNews', 'policyStories', 'worldNewsData',
  'renderPolicyStory', 'renderPolicyImage', 'safeNewsSourceUrl', 'escapeHtml', 'updateLoadMoreButton',
  'captureFilterState', 'restoreRankingState', 'handleCountryClick', 'handleTagClick', 'loadMore']) {
  const start = html.indexOf(`        function ${name}(`);
  assert(start >= 0, name);
  const end = html.indexOf('\n        }', start) + '\n        }'.length;
  let source = html.slice(start, end);
  if (name === 'applyFilters') source = source.slice(0, source.indexOf('const hasActiveFilter =')) + 'captureFiltered(filteredData); }';
  vm.runInContext(source, context);
}

// Stop the production filter immediately before sorting/rendering; exercise its real predicate.
let filtered = [];
context.captureFiltered = rows => { filtered = Array.from(rows); };
function installNews(rows) {
  context.NEWS_DATA = rows;
}
function show() { context.applyFilters(); return filtered.map(item => item.id); }
function open(search = '') { location.search = search; context.restoreFilterStateFromURL({render: false}); }
const countries = ['jp', 'cn', 'in', 'us', 'eu'];
const issue = Array.from({length: 46}, (_, i) => ({
  id: `issue${i}`, date: i < 35 ? '2026-09-17' : '2026-09-16', digestDate: '2026-09-17',
  country: countries[i % countries.length], tags: ['照明'], title: `記事${i}`, desc: '説明',
}));
// Current publication membership is authoritative even when a legacy item lacks digestDate.
delete issue[45].digestDate;
const archives = [{id: 'archive1', date: '2026-09-14', digestDate: '2026-09-16',
  country: 'jp', tags: ['照明'], title: '過去号の記事', desc: '説明'},
  {id: 'legacy1', date: '2026-09-15', country: 'jp', tags: [], title: '旧形式の記事', desc: '説明'}];
const originalDates = issue.map(item => item.date);
installNews([...issue, ...archives]);
context.window.EXTERIOR_PUBLICATION_STATUS = {issue_date: '2026-09-17', processed_through: '2026-09-17',
  target_dates: ['2026-09-17'], lookback_start: '2026-09-11', selected_count: 46,
  selected_news_ids: issue.map(item => item.id)};
context.setNewDateRangeFromNews(context.NEWS_DATA);

open();
assert.equal(elements.dateFrom.value, '2026-09-17');
assert.equal(elements.dateTo.value, '2026-09-17');
assert.equal(elements.dateBasis.hidden, true);
assert.equal(elements.dateBasis.value, 'issue');
assert.equal(context.visibleLimit, 46);
assert.equal(context.isShowingDefaultNewRange(), true);
assert.deepEqual(show(), issue.map(item => item.id), 'single issue includes all 11 earlier source dates');
assert.deepEqual(issue.map(item => item.date), originalDates, 'filter must never redate original articles');
open('?category=trend');
assert.deepEqual(show(), issue.map(item => item.id), 'removed category control cannot leave a hidden filter active');
context.updateURL();
assert(!location.search.includes('category='));
open();

context.handleCountryClick({target: {closest: () => ({dataset: {country: 'jp'}})}});
assert.equal(context.newOnly, false);
assert.deepEqual(filtered.map(item => item.id), issue.filter(item => item.country === 'jp').map(item => item.id));
assert.match(location.search, /dateBasis=issue/);
const countryURL = location.search;
open(countryURL);
assert.deepEqual(show(), issue.filter(item => item.country === 'jp').map(item => item.id), 'URL round trip retains issue basis');
context.handleTagClick({target: {closest: () => ({dataset: {tag: '照明'}})}});
assert.equal(elements.dateBasis.value, 'issue');
assert.equal(filtered.length, 10, 'tag change retains lookback items from the selected issue');

open();
context.rankingBackState = context.captureFilterState();
elements.dateBasis.value = 'source';
elements.dateFrom.value = '';
context.restoreRankingState({fromPopState: true});
assert.equal(elements.dateBasis.value, 'issue');
assert.equal(filtered.length, 46, 'return from detail restores the complete issue');

// Old links continue to mean original source dates; explicit basis is preserved in shared links.
open('?from=2026-09-17&to=2026-09-17');
assert.equal(elements.dateBasis.value, 'source');
assert.equal(show().length, 35);
assert.equal(context.isShowingDefaultNewRange(), false);
context.updateURL('push');
assert.match(location.search, /dateBasis=source/);
open(location.search);
assert.equal(show().length, 35);
open('?dateBasis=source&from=2026-09-16&to=2026-09-16');
assert.equal(show().length, 11);
open('?dateBasis=issue&from=2026-09-16&to=2026-09-16');
assert.deepEqual(show(), ['archive1'], 'older issue uses its digest date, not source date');
assert.equal(context.getNewsFilterDate(archives[1]), '2026-09-15', 'legacy records remain accessible');

open();
context.loadMore();
assert.equal(elements.dateFrom.value, '');
assert.equal(elements.dateBasis.value, 'issue');
assert.equal(filtered.length, 48, 'load more opens older issues without losing current lookback items');
const archiveURL = location.search;
open(archiveURL);
assert.equal(show().length, 48, 'archive range survives URL restore, including its blank start');

// An inverted range clears the lower bound before filtering, matching the displayed inputs.
open('?dateBasis=source&from=2026-09-18&to=2026-09-17');
assert.equal(show().length, 48);
assert.equal(elements.dateFrom.value, '');

context.window.DAILYNEWS_CONFIG.id = 'interior';
context.setNewDateRangeFromNews(context.NEWS_DATA);
open();
assert.equal(elements.dateBasis.hidden, true);
assert.equal(elements.dateBasis.value, 'source');
assert.equal(context.isShowingDefaultNewRange(), true);
assert.equal(show().length, 35, 'interior retains original publication-date filtering');
open('?dateBasis=issue&from=2026-09-16&to=2026-09-16');
assert.equal(context.getDateFilterBasis(), 'source');
assert.equal(show().length, 11, 'exterior URL parameter cannot change interior date semantics');
// A reviewed old article joins today's issue without changing its actual date.
const supplement = {id: 'supplement1', date: '2026-08-01', supplementIssueDate: '2026-09-17',
  country: 'jp', tags: ['照明'], title: '展示会の追加記事', desc: '技術の説明'};
installNews([...issue, ...archives, supplement]);
open();
assert.equal(context.getDateFilterBasis(), 'issue');
assert(show().includes(supplement.id), 'interior default New includes an earlier supplemental source');
context.handleTagClick({target: {closest: () => ({dataset: {tag: '照明'}})}});
assert(filtered.some(item => item.id === supplement.id), 'tag click keeps additions after clearing New');
context.updateURL(); open(location.search);
assert(show().includes(supplement.id), 'shared filter URL preserves issue membership');
open('?from=2026-08-01&to=2026-08-01');
assert.deepEqual(show(), [supplement.id], 'source-date search still finds the original date');
assert.equal(supplement.date, '2026-08-01');
context.NEW_DATE_RANGE = {start: '2026-09-18', end: '2026-09-18'};
assert.equal(context.isNewContent(supplement), false, 'addition stops being New in the next issue');
context.NEW_DATE_RANGE = {start: '2026-09-17', end: '2026-09-17'};
assert.equal(context.isNewContent({...supplement, duplicateOf: 'original'}), false);
context.window.DAILYNEWS_CONFIG.id = 'exterior';
open();
assert(show().includes(supplement.id), 'exterior additions do not require rewriting the automatic receipt');
open('?dateBasis=source&from=2026-09-17&to=2026-09-17');
assert(!show().includes(supplement.id), 'exterior source filter excludes earlier source dates');
open('?dateBasis=source&from=2026-08-01&to=2026-08-01');
assert.deepEqual(show(), [supplement.id]);
context.window.DAILYNEWS_POLICY_ISSUES = {'2026-09-17': [{region:'米国',stage:'改正案',title:'外装灯火の試験',summary:'外装の説明',question:'条件は？',links:[['出典','https://example.test/lamps']]}]};
for (const edition of ['interior', 'exterior']) {
  context.window.DAILYNEWS_CONFIG.id = edition;
  const id = 'policy-2026-09-17-1';
  open();
  assert(show().includes(id), 'world New includes a daily policy in either edition');
  assert.equal(context.getNewCounts(context.worldNewsData()).policy, 1);
  open('?countries=jp');
  assert(!show().includes(id), 'country feeds keep their regional articles');
  open('?q=改正案');
  assert.deepEqual(show(), [id], 'world search can use the policy stage');
  context.window.interactionsData = {[id]: {hidden: true}};
  assert(!show().includes(id));
  assert.equal(context.getNewCounts(context.worldNewsData()).policy, 0);
  context.window.interactionsData = {};
}
open('?countries=policy&from=2026-09-17&to=2026-09-17');
show();
assert(context.activeCountries.has('policy'));
assert.equal(elements.policySection.hidden, false);
assert.match(elements.policyResults.innerHTML, /外装灯火の試験/);
context.window.DAILYNEWS_CONFIG.id = 'interior';
context.window.DAILYNEWS_POLICY_ISSUES = {'2026-09-17': [{region: '欧州', stage: '審議中', title: 'EV 調達', summary: '案の説明', question: '条件は？', links: [['資料', 'https://example.test/ev']]}]};
open('?countries=policy&from=2026-09-17&to=2026-09-17&q=ev');
show();
assert.equal(elements.policySection.hidden, false);
assert.match(elements.policyResults.innerHTML, /EV 調達/);
assert.match(elements.policyResults.innerHTML, /https:\/\/example\.test\/ev/);
open('?countries=policy&from=2026-09-18&to=2026-09-18');
show();
assert.match(elements.policyResults.textContent, /指定期間の日別ニュースはありません/);
for (const edition of ['interior', 'exterior']) {
  context.window.DAILYNEWS_CONFIG.id = edition;
  const card = title => ({region: '欧州', stage: '改正案', title, summary: '', question: '', links: []});
  context.window.DAILYNEWS_POLICY_ISSUES = {'2026-09-17': [], '2026-09-16': [card('以前の灯火規則')]};
  open('?countries=policy&q=灯火');
  show();
  assert.equal(elements.policyLoadMoreBtn.hidden, false, 'an empty new issue can open matching older news');
  assert.equal(elements.policyLoadMoreBtn.textContent, 'もっと見る（過去の記事も表示）');
  context.loadMore();
  assert.match(elements.policyResults.innerHTML, /以前の灯火規則/);
  assert.equal(elements.policyLoadMoreBtn.hidden, true, 'all matching daily stories are visible');
  open(location.search);
  assert.equal(elements.dateFrom.value, '', 'reload retains expanded policy dates in both editions');
  assert.equal(elements.searchInput.value, '灯火');
  open('?countries=policy&q=シート');
  show();
  assert.equal(elements.policyLoadMoreBtn.hidden, true, 'no older match');
  open('?countries=policy&from=2026-09-14&to=2026-09-15');
  show();
  assert.equal(elements.policyLoadMoreBtn.hidden, true, 'respect a custom date range');
}
const manyIssues = {};
for (let day = 10; day <= 16; day++) {
  manyIssues[`2026-09-${day}`] = Array.from({length: 5}, (_, i) =>
    ({region: '欧州', stage: '改正案', title: `灯火 ${day}-${i}`, summary: '', question: '', links: []}));
}
context.window.DAILYNEWS_POLICY_ISSUES = manyIssues;
open('?countries=policy&from=&to=2026-09-17');
show();
assert.equal(elements.policyLoadMoreBtn.textContent, 'もっと見る (あと 5 件)');
assert.equal((elements.policyResults.innerHTML.match(/<article /g) || []).length, 30);
context.loadMore();
assert.equal((elements.policyResults.innerHTML.match(/<article /g) || []).length, 35);
assert.equal(elements.policyLoadMoreBtn.hidden, true);
open();
show();
assert.equal(elements.policySection.hidden, true);
console.log('Date UI: issues, filters, archives, supplements and both policy editions PASS');
