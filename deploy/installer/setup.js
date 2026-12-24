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
  invitation: ['Подключение к центру', 'Откройте SCC на основном компьютере и нажмите «Пригласить компьютер». Оба компьютера должны быть в одной локальной сети.'],
  verify: ['Проверьте код', 'Убедитесь, что на экране центра показан тот же код. Подтвердите совпадение на обоих компьютерах.'],
  paired: ['Связь с центром', 'Центр может наблюдать за Syncthing. Передача файлов через браузер отключена, пока нет разрешённого источника.'],
  device: ['Служба запущена', 'Связь с центром и время последнего обмена можно проверить на основном компьютере.'],
  failed: ['Запуск приостановлен'],
  stopped: ['SCC завершает работу', 'Закройте вкладку. При следующем запуске ваши настройки сохранятся.'],
}
const advice = {
  starting: 'Проверьте доступ к папке SCC и завершите предыдущий запуск.',
  connecting: 'Проверьте доступность выбранного профиля Syncthing.',
  registering: 'Не удалось добавить компьютер. Убедитесь, что выбранный Syncthing работает.',
  api: 'Не удалось открыть панель. Проверьте целостность комплекта и повторите запуск.',
  database: 'Проверьте место на диске и доступ к профилю. В Windows попробуйте распаковать SCC в папку с латинскими буквами в пути.',
  migrations: 'Не удалось подготовить базу. Сохраните профиль и проверьте версию сборки.',
  worker: 'Проверьте, что предыдущий запуск SCC завершён.',
  agent: 'Проверьте доступность профиля локальной службы.',
}
let timer, busy = false
let revision = 0, failedReads = 0
class InvalidSession extends Error {}
async function request(action, body) {
  const response = await fetch(action, {
    method: action === 'state' ? 'GET' : 'POST',
    signal: action === 'state' ? AbortSignal.timeout(12000) : undefined,
    headers: {'X-SCC-Setup': key || '', 'Content-Type': 'application/json'},
    body: body && JSON.stringify(body),
  })
  if (!response.ok) {
    if (response.status === 403) throw new InvalidSession('Откройте SCC заново с этого компьютера.')
    if (action === 'enable' || action === 'disable') {
      throw Error('Автозапуск не изменён. Проверьте разрешение на фоновый запуск и повторите выбор.')
    }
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
function render({stage, actions, failure, progress, startup, syncthing, lan, link, proof, link_error, role}) {
  const [title, detail] = descriptions[stage]
  const entering = currentStage !== stage || !byId('connection').hidden
  byId('wizard').hidden = byId('footer').hidden = false
  byId('connection').hidden = true
  byId('wizard').toggleAttribute('data-failed', stage === 'failed')
  byId('title').textContent = title
  if (stage !== 'owner') byId('password').value = ''
  if (stage !== 'ready') byId('auth-password').value = ''
  if (entering && currentStage) byId('title').focus({preventScroll: true})
  byId('detail').textContent = failure ? advice[failure] || 'Повторите запуск SCC.' : detail || 'Это может занять несколько минут.'
  if (stage === 'failed' && descriptions[failure]) {
    byId('detail').textContent = 'Этап «' + descriptions[failure][0] + '». ' + byId('detail').textContent
  }
  byId('permissions').hidden = !lan || !['choose', 'invitation'].includes(stage)
  if (stage === 'invitation' && !lan) byId('detail').textContent = 'Для подключения нужен готовый профиль службы или полная сборка SCC.'
  if (stage === 'source' && role === 'device' && !syncthing.problem) byId('detail').textContent = 'После подтверждения центр увидит имя компьютера и состояние текущих папок. Управление и доступ к файлам останутся выключены.'
  renderSource(stage, syncthing)
  renderLan(stage, lan, link, proof, link_error)
  byId('choices').hidden = stage !== 'choose'
  byId('owner').hidden = stage !== 'owner'
  byId('invite-now').hidden = !lan
  byId('open').hidden = stage !== 'ready'
  byId('startup').hidden = startup == null || !['source', 'owner', 'ready', 'device', 'invitation', 'paired'].includes(stage)
  byId('startup-hint').hidden = byId('startup').hidden
  byId('auto').checked = Boolean(startup)
  document.querySelectorAll('[data-action]').forEach(button => {
    button.hidden = !actions.includes(button.dataset.action) || (stage === 'invitation' && lan && button.dataset.action === 'retry')
  })
  byId('progress').value = progress
  const working = ['starting', 'connecting', 'database', 'migrations', 'registering', 'worker', 'api', 'agent'].includes(stage)
  byId('progress').hidden = !working
  clearTimeout(timer)
  if (working || ['device', 'ready', 'paired'].includes(stage)) {
    timer = setTimeout(refresh, working ? 550 : lan ? 2000 : 5000)
  }
}
function warn(error) {
  byId('notice').textContent = error instanceof TypeError ?
    'Ответ не получен. Проверьте текущий этап перед повтором действия.' : error.message
}
// A lost reply never authorizes replaying a command. Re-read state instead.
function cancelRead() {
  clearTimeout(timer)
  revision++
}
async function refresh() {
  cancelRead()
  const requestId = revision
  byId('check-now').disabled = true
  try {
    const state = await request('state')
    if (requestId !== revision) return
    if (!Object.hasOwn(descriptions, state.stage) || !Array.isArray(state.actions)) {
      throw new InvalidSession('Откройте актуальную версию SCC на этом компьютере.')
    }
    render(state)
    failedReads = 0
  } catch (error) {
    if (requestId !== revision) return
    const invalid = error instanceof InvalidSession
    const entering = byId('connection').hidden
    byId('wizard').hidden = byId('footer').hidden = true
    byId('connection').hidden = false
    byId('connection-title').textContent = invalid ? 'Сеанс настройки завершён' : 'Нет связи с SCC'
    byId('connection-detail').textContent = invalid ? error.message :
      'Проверяем состояние автоматически. Если SCC остановлен, откройте его снова на этом компьютере.'
    byId('check-now').hidden = invalid
    byId('check-now').disabled = false
    if (entering) byId('connection-title').focus()
    if (invalid) {
      sessionStorage.removeItem('scc-setup')
      byId('password').value = byId('auth-password').value = ''
    } else {
      failedReads = Math.min(failedReads + 1, 5)
      timer = setTimeout(refresh, Math.min(1000 * 2 ** (failedReads - 1), 10000))
    }
  }
}
byId('check-now').onclick = refresh
async function act(action, data, inviteNow = false) {
  if (busy) return
  busy = true
  cancelRead()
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
      if (signIn.ok) {
        if (!inviteNow) { location.replace('/'); return }
        csrf = (await signIn.json()).csrf_token
        await lanRequest('invite')
      } else {
        warn(Error('Владелец создан. Откройте панель и войдите с сохранённым паролем.'))
      }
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
  act('owner', {login: byId('login').value.trim().toLowerCase(), password: byId('password').value}, e.submitter?.id === 'invite-now')
}
let currentStage, currentProof, csrf
const lanButtons = names => document.querySelectorAll('[data-lan]').forEach(button => {
  button.hidden = !names.includes(button.dataset.lan)
})
function lanText(title, detail, code = '') {
  byId('lan-heading').textContent = title
  byId('lan-detail').textContent = detail
  byId('lan-code').textContent = code
  byId('lan-code').hidden = !code
}
const pairingError = 'Не удалось подключиться. Проверьте сеть и срок приглашения.'
async function lanRequest(action, data = {}) {
  const response = await fetch('lan/' + action, {
    method: action === 'status' ? 'GET' : 'POST',
    headers: {'X-SCC-Setup': key || '', 'X-CSRF-Token': csrf || '', 'Content-Type': 'application/json'},
    body: action === 'status' ? undefined : JSON.stringify(data)
  })
  if (!response.ok) throw Error(pairingError)
  if (response.status === 200) return response.json()
}
async function showObservers() {
  const box = byId('observers')
  const response = await fetch('/api/agents')
  if (!response.ok || currentStage !== 'ready') { box.hidden = true; return }
  const agents = (await response.json()).items.filter(row => ['online','offline'].includes(row.status))
  const rows = agents.map(agent => {
    const row = document.createElement('div')
    const status = agent.status !== 'online' ? 'Нет связи' : agent.observation_fresh ? 'На связи' : 'Нет свежих данных'
    const source = agent.folders.some(folder => folder.allow_files)
    const transfer = source ? 'Доступ к файлам проверяется в панели' : 'Передача файлов отключена'
    row.textContent = agent.display_name + ' · ' + status + ' · ' + transfer
    return row
  })
  box.replaceChildren(...rows)
  box.hidden = !rows.length
}
async function ownerPanel() {
  const session = await fetch('/api/auth/me')
  if (currentStage !== 'ready') return
  if (!session.ok) {
    csrf = null
    currentProof = null
    byId('observers').hidden = true
    lanButtons(['invite'])
    lanText('Другие компьютеры', 'Для приглашения потребуется войти в центр.')
    return
  }
  csrf = (await session.json()).csrf_token
  const info = await lanRequest('status')
  if (currentStage !== 'ready') return
  byId('auth').hidden = true
  currentProof = info.proof
  byId('observers').hidden = true
  if (!info.expires) {
    showObservers().catch(warn)
    lanText('Другие компьютеры', info.unavailable ? 'Сетевой порт недоступен. Повторите запуск.' : 'Разрешите устройству в локальной сети передавать сведения о синхронизации.')
    lanButtons(info.listening ? ['invite', 'disable'] : info.known ? ['invite', 'enable'] : ['invite'])
    if (!info.listening && info.known) byId('lan-detail').textContent = 'Приём в локальной сети остановлен. Подключённые компьютеры возобновят отправку состояния после включения.'
  } else if (info.proof) {
    lanText(info.approved ? 'Ожидаем подтверждения' : 'Проверьте код на обоих экранах', info.approved ? 'Завершите подключение на втором компьютере.' : 'Если коды отличаются, отзовите приглашение.', info.proof)
    lanButtons(info.approved ? ['cancel'] : ['approve','cancel'])
  } else {
    const left = Math.floor(info.expires / 60) + ' мин ' + info.expires % 60 + ' с'
    lanText('Приглашение действует ещё ' + left, 'На втором компьютере откройте SCC и выберите «Подключиться к центру». Если поиск не сработал, введите код ниже.', info.codes.join('\n'))
    lanButtons(['cancel'])
  }
}
function renderLan(stage, enabled, link, proof, error) {
  const entering = stage !== currentStage
  currentStage = stage
  byId('pairing').hidden = !enabled || !['ready','invitation','verify','paired'].includes(stage)
  if (byId('pairing').hidden) return
  if (entering) {
    lanButtons([])
    byId('auth').hidden = byId('found').hidden = byId('observers').hidden = true
    byId('join').hidden = stage !== 'invitation'
  }
  if (stage === 'ready') {
    ownerPanel().catch(warn)
  } else if (stage === 'invitation') {
    lanText('Поиск центра', error ? pairingError : 'Можно выбрать найденный центр или ввести код вручную.')
    lanButtons(['find'])
    if (entering) findCenters().catch(warn)
  } else if (stage === 'verify') {
    currentProof = proof
    lanText('Код проверки', 'После подтверждения центр увидит имя этого компьютера и состояние его папок.', proof)
    lanButtons(['confirm','decline'])
  } else if (stage === 'paired') {
    const statuses = {
      waiting: 'Ожидаем подтверждения владельца',
      connecting: 'Устанавливаем соединение',
      online: 'Связь установлена',
      offline: 'Нет связи. Ищем тот же центр в сети.',
      denied: 'Приглашение недействительно или доступ отозван',
      duplicate: 'Устройство уже зарегистрировано',
      source_error: 'Центр доступен. Проверьте локальный Syncthing.'
    }
    lanText(statuses[link], link === 'online' ? 'Наблюдение работает. Эту вкладку можно закрыть.' : 'Состояние синхронизации пока не подтверждено.', link === 'waiting' && proof ? proof : '')
    lanButtons(['denied','duplicate'].includes(link) ? ['forget'] : [])
  }
}
async function findCenters() {
  byId('found').replaceChildren()
  const {codes} = await lanRequest('find')
  if (currentStage !== 'invitation') return
  for (const code of codes) {
    const button = document.createElement('button')
    button.textContent = 'Подключить · ' + code
    button.onclick = () => linkAction('join', {code})
    byId('found').append(button)
  }
  byId('found').hidden = !codes.length
  if (codes.length) lanText('Найденные центры', 'Выберите код, который видите на основном компьютере.')
}
async function linkAction(action, data = {}) {
  if (busy) return
  if (action === 'invite' && !csrf) {
    byId('auth').hidden = false
    byId('auth-password').focus()
    return
  }
  busy = true
  cancelRead()
  byId('notice').textContent = ''
  try {
    if (action === 'find') await findCenters()
    else await lanRequest(action, {...data, proof:currentProof})
  } catch (error) {
    warn(error)
  } finally {
    busy = false
    await refresh()
  }
}
document.querySelectorAll('[data-lan]').forEach(button => {
  button.onclick = () => linkAction(button.dataset.lan)
})
byId('join').onsubmit = event => {
  event.preventDefault()
  linkAction('join', {code:byId('locator').value.trim()})
}
byId('auth').onsubmit = async event => {
  event.preventDefault()
  const password = byId('auth-password').value
  byId('auth-password').value = ''
  try {
    const response = await fetch('/api/auth/login', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({login:byId('auth-login').value.trim().toLowerCase(), password})
    })
    if (!response.ok) throw Error('Не удалось войти. Проверьте имя и пароль владельца.')
    csrf = (await response.json()).csrf_token
    byId('auth').hidden = true
    await linkAction('invite')
  } catch (error) { warn(error) }
}
refresh()
