'use strict'
const byId = id => document.getElementById(id)
const key = location.hash.slice(1) || sessionStorage.getItem('scc-setup')
history.replaceState(null, '', location.pathname)
if (key) sessionStorage.setItem('scc-setup', key)
const descriptions = {
  choose: ['Как использовать этот компьютер?', 'Выберите роль. Центр нужен только на одном компьютере.'],
  starting: ['Подготавливаем установку'],
  source: ['Подключите Syncthing', 'Центр добавит этот компьютер и его папки для наблюдения. Доступ к файлам и настройкам останется без изменений.'],
  connecting: ['Проверяем Syncthing'],
  registering: ['Добавляем этот компьютер и его папки'],
  database: ['Запускаем локальную базу'],
  migrations: ['Подготавливаем хранилище настроек'],
  worker: ['Запускаем расписания'],
  api: ['Проверяем панель'],
  owner: ['Создайте владельца', 'Эта учётная запись нужна для управления центром. Сохраните пароль в надёжном месте.'],
  ready: ['Центр работает', 'Можно закрыть эту вкладку. Для управления запуском снова откройте SCC на компьютере.'],
  agent: ['Проверяем локальную службу'],
  invitation: ['Нужен профиль устройства', 'Профиль службы SCC не найден. В этой версии можно запустить ранее подключённую службу или выбрать роль центра.'],
  device: ['Служба запущена', 'Связь с центром и время последнего обмена можно проверить на основном компьютере.'],
  failed: ['Запуск приостановлен'],
  stopped: ['SCC завершает работу', 'Закройте вкладку. При следующем запуске ваши настройки сохранятся.'],
}
const advice = {
  database: 'Проверьте место на диске и доступ к профилю. В Windows попробуйте распаковать SCC в папку с латинскими буквами в пути.',
  migrations: 'Не удалось подготовить базу. Сохраните профиль и проверьте версию сборки.',
  worker: 'Проверьте, что предыдущий запуск SCC завершён.',
  agent: 'Проверьте доступность профиля локальной службы.',
}
let timer, busy = false
async function request(action, body) {
  const response = await fetch(action, {
    method: action === 'state' ? 'GET' : 'POST',
    headers: {'X-SCC-Setup': key || '', 'Content-Type': 'application/json'},
    body: body && JSON.stringify(body),
  })
  if (!response.ok) {
    if (response.status === 403) throw Error('Откройте SCC заново с этого компьютера.')
    if (response.status === 422) throw Error('Проверьте имя и пароль. Используйте латинские буквы и цифры в имени.')
    throw Error('Не удалось выполнить действие. Проверьте состояние установки.')
  }
  if (action === 'state') return response.json()
}
function renderSource(stage, sync) {
  const advice = {
    version: 'Для подключения нужен Syncthing 2.1.7. Можно продолжить без подключения.',
    unsupported: 'Нужен локальный интерфейс HTTP на 127.0.0.1. SCC не меняет настройки существующей установки.',
    identity_mismatch: 'Идентификатор устройства изменился. Восстановите исходный профиль и повторите подключение.',
    profile: 'Не удалось прочитать профиль. Проверьте права доступа и целостность файлов.',
    auth_error: 'Syncthing отклонил доступ. Проверьте, что запущен выбранный профиль.',
    bundle: 'Проверка комплекта не прошла. Распакуйте полную сборку SCC в новую папку.',
    startup: 'Не удалось запустить Syncthing. Проверьте, свободен ли порт и доступен ли профиль.',
    registration: 'Не удалось добавить компьютер и его папки. Повторите подключение.',
  }
  const problem = sync?.problem
  const reason = advice[problem] || 'Нет связи с Syncthing. Для существующего профиля запустите его службу и повторите подключение.'
  const choices = sync?.choices || []
  byId('sources').hidden = stage !== 'source'
  document.querySelectorAll('[data-source]').forEach(button => {
    button.hidden = !choices.includes(button.dataset.source)
  })
  if (stage === 'source' && problem) byId('detail').textContent = reason
  const status = byId('sync-status')
  status.hidden = !['ready', 'owner'].includes(stage) || !sync?.source
  status.toggleAttribute('data-warn', Boolean(problem))
  status.textContent = problem ? reason : 'Syncthing подключён · Только наблюдение'
}
function render({stage, actions, failure, progress, startup, syncthing}) {
  const [title, detail] = descriptions[stage]
  byId('title').textContent = title
  byId('detail').textContent = failure ? advice[failure] || 'Повторите запуск SCC.' : detail || 'Это может занять несколько минут.'
  renderSource(stage, syncthing)
  byId('choices').hidden = stage !== 'choose'
  byId('owner').hidden = stage !== 'owner'
  byId('open').hidden = stage !== 'ready'
  byId('startup').hidden = startup == null || !['source', 'owner', 'ready', 'device'].includes(stage)
  byId('auto').checked = Boolean(startup)
  document.querySelectorAll('[data-action]').forEach(button => {
    button.hidden = !actions.includes(button.dataset.action)
  })
  byId('progress').value = progress
  const working = stage !== 'source' && actions.length === 1 && actions[0] === 'stop'
  byId('progress').hidden = !working
  clearTimeout(timer)
  if (working || stage === 'device' || stage === 'ready') {
    timer = setTimeout(refresh, working ? 550 : 5000)
  }
}
function warn(error) {
  byId('notice').textContent = error instanceof TypeError ?
    'Связь с SCC прервана. Откройте приложение заново.' : error.message
}
async function refresh() {
  try { render(await request('state')) } catch (error) { warn(error) }
}
async function act(action, data) {
  if (busy) return
  busy = true
  clearTimeout(timer)
  document.querySelectorAll('button,input').forEach(el => { el.disabled = true })
  byId('notice').textContent = ''
  try {
    await request(action, data)
    if (action === 'stop') {
      sessionStorage.removeItem('scc-setup')
      render({stage: 'stopped', actions: [], progress: 0})
      return
    }
    if (action === 'owner') {
      byId('password').value = ''
      const signIn = await fetch('/api/auth/login', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)
      })
      if (signIn.ok) { location.replace('/'); return }
    }
    await refresh()
  } catch (error) {
    warn(error)
    await refresh()
  } finally {
    busy = false
    document.querySelectorAll('button,input').forEach(el => { el.disabled = false })
  }
}
document.querySelectorAll('[data-action]').forEach(button => {
  button.onclick = () => act(button.dataset.action)
})
document.querySelectorAll('[data-source]').forEach(button => {
  button.onclick = () => act('source/' + button.dataset.source)
})
byId('auto').onchange = e => act(e.target.checked ? 'enable' : 'disable')
byId('owner').onsubmit = e => {
  e.preventDefault()
  act('owner', {login: byId('login').value.trim().toLowerCase(), password: byId('password').value})
}
refresh()
