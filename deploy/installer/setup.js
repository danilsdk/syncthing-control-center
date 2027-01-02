'use strict'
const byId = id => document.getElementById(id)
const inWindow = !!document.querySelector('meta[name="scc-desktop"][content="1"]')
const key = inWindow ? 'desktop-v1' : location.hash.slice(1) || sessionStorage.getItem('scc-setup')
history.replaceState(null, '', location.pathname)
if (key) sessionStorage.setItem('scc-setup', key)
const descriptions = {
  choose: ['Как использовать этот компьютер?', 'Выберите роль. Центр нужен только на одном компьютере.'],
  starting: ['Подготавливаем установку'],
  checkpoint: ['Проверяем сборку и контрольную копию', 'При смене сборки сохраняем настройки и историю до открытия базы.'],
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
  updating: ['Обновляем центр', 'Проверяем запуск и службы. Мастер откроется в новой вкладке. После прерывания запустите SCC ещё раз.'],
  recovering: ['Восстанавливаем центр', 'Проверяем копию, пароль владельца, запуск базы и служб. Дождитесь результата.'],
  failed: ['Запуск приостановлен'],
  removing: ['Удаляем SCC', 'Дождитесь проверки результата.'],
  transferring: ['Проверяем передачу управления', 'При обрыве откройте мастер ещё раз. Не создавайте другой центр.'],
  retired: ['Управление передано', 'Службы этого центра остановлены. Сохраните файл, перенесите его на компьютер, выдавший код, и подтвердите приём в его мастере. Другие компьютеры его не примут.'],
  stopped: ['SCC завершает работу', 'Закройте вкладку. При следующем запуске ваши настройки сохранятся.'],
}
if (inWindow) Object.assign(descriptions, {
  invitation: ['Подключение к центру', 'Откройте раздел «Устройства» на основном компьютере и нажмите «Добавить компьютер». Оба компьютера должны быть в одной локальной сети.'],
  ready: ['Центр работает', 'Откройте панель или выберите действие обслуживания. Закрытие окна не останавливает службы.'],
  paired: ['Связь с центром', 'Проверяйте запросы на этом компьютере. Для управления папками нужны отдельные разрешения.'],
  updating: ['Обновляем центр', 'Проверяем запуск и службы. После подключения приложение покажет результат.'],
  stopped: ['SCC завершает работу', 'При следующем запуске ваши настройки сохранятся.'],
})
const advice = {
  database_path: 'PostgreSQL не может открыть каталог профиля в текущей кодировке Windows. Сохраните прежний профиль. Для первого запуска используйте учётную запись Windows с совместимым путём.',
  checkpoint: 'Проверьте свободное место и доступ к профилю. Завершите предыдущий запуск SCC. Используйте совместимую сборку и сохраните имеющиеся копии.',
  starting: 'Проверьте доступ к папке SCC и завершите предыдущий запуск.',
  connecting: 'Проверьте доступность выбранного профиля Syncthing.',
  registering: 'Не удалось добавить компьютер. Убедитесь, что выбранный Syncthing работает.',
  api: 'Не удалось открыть панель. Проверьте целостность комплекта и повторите запуск.',
  database: inWindow ? 'Не удалось запустить базу. Проверьте свободное место и повторите запуск. Если доступна резервная копия, откройте восстановление.' : 'Проверьте место на диске и доступ к профилю. В Windows попробуйте распаковать SCC в папку с латинскими буквами в пути.',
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
    headers: {'X-SCC-Setup': key || '', 'Content-Type': 'application/json',
      ...(inWindow && action !== 'state' && csrf ? {'X-CSRF-Token': csrf} : {})},
    body: body && JSON.stringify(body),
  })
  if (!response.ok) {
    if (response.headers.get('X-SCC-Observer') === '1') {
      location.replace('/#/overview')
      throw new InvalidSession('Открываем доступные папки.')
    }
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
    unsupported: inWindow ? 'Не удалось подключить существующий Syncthing. Выберите встроенную службу или продолжите без подключения.' : 'Нужен локальный интерфейс HTTP на 127.0.0.1. SCC не меняет настройки существующей установки.',
    identity_mismatch: 'Идентификатор устройства изменился. Восстановите исходный профиль и повторите подключение.',
    profile: 'Не удалось прочитать профиль. Проверьте права доступа и целостность файлов.',
    auth_error: 'Syncthing отклонил доступ. Проверьте, что запущен выбранный профиль.',
    bundle: inWindow ? 'Не удалось проверить компоненты. Восстановите установку SCC.' : 'Проверка комплекта не прошла. Распакуйте полную сборку SCC в новую папку.',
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
  status.textContent = problem ? reason : 'Syncthing подключён · Наблюдение'
}
function render({stage, actions, recovery, operation, failure, progress, startup, syncthing, lan, link, proof, link_error, role, removal_pending, device_summary}) {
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
  removalView(role, stage)
  byId('removal-pending').hidden = !removal_pending
  transferView(stage, operation, lan)
  byId('recovery').hidden = !recovery
  if (!recovery) byId('recovery').open = false
  const result = byId('recovery-result')
  result.textContent = {
    updated: 'Установленная сборка проверена. Центр и службы работают.',
    rolled_back: 'Обновление прервано. Возвращены прежняя сборка и профиль. Центр проверен.',
    restored: 'Центр восстановлен. База, панель и службы проверены. Войдите заново.',
    denied: 'Проверьте пароль владельца копии и права доступа к диску.',
    space: 'Недостаточно места. Освободите место для второй базы и повторите.',
    restore: 'Не удалось восстановить центр. Проверьте копию, версию и подключение Syncthing.',
    interrupted: 'Не удалось завершить переключение. Проверьте доступ к диску и повторите запуск.',
  }[operation] || ''
  result.hidden = !result.textContent
  canShare = syncthing?.source && !syncthing.problem
  const currentLink = device_summary && !device_summary.fresh && link === 'online' ? 'offline' : link
  renderLan(stage, lan, currentLink, proof, link_error)
  renderDeviceSummary(device_summary)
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
  const working = ['transferring', 'updating', 'recovering', 'starting', 'checkpoint', 'connecting', 'database', 'migrations', 'registering', 'worker', 'api', 'agent'].includes(stage)
  byId('progress').hidden = !working
  clearTimeout(timer)
  if (working || ['device', 'ready', 'paired'].includes(stage)) {
    timer = setTimeout(refresh, working ? 550 : lan ? 2000 : 5000)
  }
}
let removalStamp, removalRole
function resetRemoval() {
  removalStamp = null
  byId('removal-form').hidden = true
  byId('removal-consent').checked = false
  byId('review-removal').hidden = false
  byId('removal-status').textContent = ''
}
function removalView(role, stage) {
  const active = role === 'center' ? stage === 'ready' :
    role === 'device' && ['device', 'paired', 'invitation'].includes(stage)
  byId('uninstall').hidden = !active
  if (role !== removalRole || !active) resetRemoval()
  removalRole = role
  byId('removal-role').textContent = role === 'center' ?
    'Этот компьютер — центр. Расписания и уведомления перестанут работать. Для удаления войдите как владелец.' :
    'Этот компьютер — служба. Центр перестанет получать сведения об этом устройстве.'
}
byId('keep-program').onclick = () => {
  resetRemoval()
  byId('uninstall').open = false
}
byId('uninstall').ontoggle = () => { if (!byId('uninstall').open) resetRemoval() }
async function removalResult(ticket) {
  cancelRead()
  sessionStorage.removeItem('scc-setup')
  const heading = document.createElement('h1')
  const detail = document.createElement('p')
  heading.tabIndex = -1
  heading.setAttribute('aria-live', 'polite')
  heading.textContent = 'Удаляем SCC'
  detail.textContent = 'Дожидаемся остановки служб и проверяем файлы.'
  document.querySelector('main').replaceChildren(heading, detail)
  heading.focus()
  try {
    if (ticket?.v !== 1 || typeof ticket.id !== 'string' || !/^[a-f0-9]{32}$/.test(ticket.id)) throw TypeError()
    if (inWindow) {
      if (Object.keys(ticket).length !== 4 || ticket.action !== 'removal' || ticket.status !== 'unknown') throw TypeError()
      heading.textContent = 'Запрос на удаление принят'
      detail.textContent = 'Закройте окно, чтобы освободить файлы программы. Удаление пока не подтверждено. Профиль и ваши папки сохраняются.'
      return
    }
    if (!Number.isInteger(ticket.port) || ticket.port < 1024 || ticket.port > 65535) throw TypeError()
    // Keep this document and its own strings. No navigation, credentials or command replay.
    const deadline = performance.now() + 120000
    while (performance.now() < deadline) {
      const response = await fetch('http://127.0.0.1:' + ticket.port + '/result', {
        credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer',
        cache: 'no-store', signal: AbortSignal.timeout(5000),
      })
      const length = Number(response.headers.get('Content-Length'))
      if (!response.ok || response.headers.get('Content-Type') !== 'application/json' ||
          response.headers.has('Content-Encoding') || !(length > 0 && length <= 256)) throw TypeError()
      const result = await response.json()
      if (result.v !== 1 || result.id !== ticket.id) throw TypeError()
      if (result.status === 'removed') {
        heading.textContent = 'SCC удалён'
        detail.textContent = 'Автозапуск отключён. Ваши папки и внешний Syncthing сохранены. Остались профиль, ключи, база, копии центра, прежние сборки и временные компоненты. Для возврата откройте новый комплект под той же учётной записью.'
        return
      }
      if (result.status !== 'waiting') break
      await new Promise(resolve => setTimeout(resolve, 1000))
    }
  } catch {
    // Lost contact with the helper never proves a successful removal.
  }
  heading.textContent = 'Удаление не подтверждено'
  detail.textContent = 'Закройте программы, использующие комплект, и откройте SCC снова. Если прежний комплект недоступен, откройте новый. Профиль и ваши папки сохраняются.'
}
async function removeKit(apply) {
  if (busy) return
  busy = true
  cancelRead()
  const status = byId('removal-status')
  status.textContent = apply ? 'Ещё раз проверяем файлы…' : 'Проверяем состав установки…'
  const keep = byId('keep-program')
  keep.disabled = apply
  let leaving = false
  try {
    const response = await fetch('removal/' + (apply ? 'apply' : 'check'), {
      method: 'POST', headers: {'X-SCC-Setup': key, 'X-CSRF-Token': csrf || '', 'Content-Type': 'application/json'},
      body: JSON.stringify({role: removalRole, stamp: removalStamp, confirm: apply}),
    })
    if (!response.ok) throw Error([401, 403].includes(response.status) ?
      'Войдите как владелец и повторите проверку.' :
      'Не удалось подтвердить состав установки или автозапуск. Проверьте права, посторонние файлы и ссылки. Повторите проверку.')
    const result = await response.json()
    if (apply) {
      leaving = true
      await removalResult(result)
    } else if (byId('uninstall').open) {
      removalStamp = result.stamp
      status.textContent = 'Проверено файлов программы — ' + result.files + (result.startup ?
        '. Подтверждён автозапуск SCC.' : '. Автозапуск выключен.')
      byId('review-removal').hidden = true
      byId('removal-form').hidden = false
    }
  } catch (error) {
    resetRemoval()
    status.textContent = error instanceof TypeError ?
      'Результат не получен. Откройте SCC повторно и проверьте состояние установки.' : error.message
  } finally {
    busy = false
    keep.disabled = false
    if (!leaving) await refresh()
  }
}
byId('review-removal').onclick = () => removeKit(false)
byId('removal-form').onsubmit = event => {
  event.preventDefault()
  if (removalStamp && byId('removal-consent').checked) removeKit(true)
}
function transferView(stage, result, lan) {
  byId('send-center').hidden = !lan || stage !== 'ready'
  byId('receive-center').hidden = !lan || stage !== 'choose'
  byId('download-center').hidden = stage !== 'retired'
  if (stage !== 'choose') {
    byId('transfer-code').textContent = ''
    byId('transfer-code').hidden = byId('receive-form').hidden = true
    byId('transfer-file').value = ''
  }
  if (stage !== 'ready') {
    byId('send-code').value = ''
    byId('send-consent').checked = false
  }
  const note = byId('transfer-status')
  note.textContent = {
    received: 'Перенос проверен. Войдите заново. Подключите местный Syncthing как новый экземпляр без прежних разрешений. Подтвердите доверие к устройствам через новые приглашения. Прежний VPS не отсоединён.',
    invalid_transfer: 'Файл повреждён или предназначен для другого компьютера. Сохраните его ещё раз на исходном центре и повторите.',
    send_failed: 'Остановка и передача не подтверждены. Проверьте диск и повторите запуск здесь. Не запускайте другой центр.',
    receive_failed: 'Активация не подтверждена. Проверьте место и версию SCC. Повторите запуск на этом компьютере.',
  }[result] || ''
  note.hidden = !note.textContent
}
async function handover(action, data) {
  if (busy) return
  busy = true
  cancelRead()
  byId('notice').textContent = ''
  try {
    const headers = {'X-SCC-Setup': key, 'X-CSRF-Token': csrf || ''}
    if (action === 'receive') headers['X-SCC-Receive'] = 'confirm'
    const response = await fetch('transfer/' + action, {method: 'POST', headers, body: data})
    if (!response.ok) throw Error('Проверьте код, вход владельца и состояние профиля. Для приёма нужен новый профиль.')
    if (action === 'code') {
      byId('transfer-code').textContent = (await response.json()).code.match(/.{4}/g).join(' ')
      byId('transfer-code').hidden = byId('receive-form').hidden = false
    } else if (action === 'download') {
      const file = document.createElement('a')
      file.href = URL.createObjectURL(await response.blob())
      file.download = 'SCC.sccmove'
      file.click()
      setTimeout(() => URL.revokeObjectURL(file.href), 60000)
    }
  } catch (error) {
    warn(error)
  } finally {
    busy = false
    await refresh()
  }
}
byId('recipient').onclick = () => handover('code')
byId('download-center').onclick = () => handover('download')
byId('send-form').onsubmit = event => {
  event.preventDefault()
  handover('send', JSON.stringify({code: byId('send-code').value, retire: true}))
}
byId('receive-form').onsubmit = event => {
  event.preventDefault()
  handover('receive', byId('transfer-file').files[0])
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
      inWindow ? 'Проверяем связь с местной службой. Нажмите «Проверить сейчас», чтобы повторить проверку.' :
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
let shareVersion = 0, sharing = false, shareState, canShare
const phaseText = {
  idle: 'Выберите компьютер и папку на этом устройстве. Затем подтвердите запрос на втором компьютере.',
  waiting: 'Откройте SCC на втором компьютере. Выберите там папку и разрешите обмен.',
  offered: 'Центр предлагает обмен папкой. Выберите, где будут храниться файлы на этом компьютере.',
  selected: 'Проверьте выбранную папку. После вашего разрешения владелец сможет запустить обмен.',
  allowed: 'Разрешение получено. Завершите настройку в центре.',
  review: 'Оба компьютера готовы. Проверьте изменения перед запуском.',
  applying: 'Проверяем настройки на обоих компьютерах…',
  pending: 'Нет подтверждения всех шагов. Восстановите связь. Перед продолжением SCC проверит, что уже выполнено.',
  verified: 'Настройки подтверждены на обоих компьютерах. Ход синхронизации появится в панели после обновления данных.',
  declined: 'Второй компьютер отклонил запрос.',
  cancelled: 'Запрос остановлен.',
  expired: 'Время подтверждения истекло.',
  changed: 'Состав группы, путь к папке или разрешения изменились. Обмен остановлен. Снова проверьте участников и папку на обоих компьютерах и создайте новый запрос.'
}
const actions = {add_device:'связать устройства', create_folder:'подключить папку', add_member:'добавить участника'}
function peers(agents) {
  const box = byId('share-agent')
  const rows = agents.filter(a => a.node_id && a.agent_id !== shareState?.self_agent && a.status === 'online' && a.observation_fresh &&
    (!a.folders.some(f => f.allow_files || f.allow_pause) || shareState?.control_agents?.includes(a.agent_id)))
  const options = rows.map(a => new Option(a.display_name + ' · ' + a.device_id.slice(0,7), a.agent_id))
  const selected = box.value
  if (options.map(o => o.value + o.text).join() !== Array.from(box.options, o => o.value + o.text).join()) {
    box.replaceChildren(...options)
    if (selected) box.value = selected
  }
}
function drawPause(items) {
  const box = byId('pause-folders')
  const signature = JSON.stringify(items)
  byId('pause-consent').hidden = !items.length
  if (box.dataset.entries === signature) return
  box.dataset.entries = signature
  box.replaceChildren(...items.map(item => {
    const row = document.createElement('div')
    const label = document.createElement('strong')
    label.textContent = item.path
    row.append(label)
    const button = (text, action) => {
      const control = document.createElement('button')
      control.textContent = text
      control.onclick = async () => {
        if (sharing) return
        sharing = true
        control.disabled = true
        try { await shareRequest(action, {operation:item.operation}) }
        catch (error) { warn(error) }
        finally { sharing = false; control.disabled = false }
      }
      row.append(control)
    }
    if (item.status === 'waiting') {
      button('Разрешить управление паузой', 'pause-allow')
      button('Только наблюдение', 'pause-deny')
    } else {
      row.append('При отзыве состояние папки не изменится. Если обмен приостановлен, сначала возобновите его в центре.')
      button('Отозвать право на паузу', 'pause-deny')
    }
    return row
  }))
}
let peerBusy = false, peerVersion = 0, peerList = null, peerMessage = ''
function hidePeer() {
  peerVersion++
  peerList = null
  peerMessage = ''
  const box = byId('peer-content')
  box.replaceChildren()
  delete box.dataset.view
  byId('peer-transfer').hidden = true
}

function drawPeer(data) {
  if (!inWindow || peerBusy) return
  const center = currentStage === 'ready'
  const controls = (data.controls || []).filter(r => r.active)
  const pending = data.direct
  if (pending || !controls.some(row => row.operation === peerList?.operation)) peerList = null
  if (!pending && !peerList && !peerMessage) {
    byId('peer-transfer').hidden = true
    return
  }
  byId('peer-transfer').hidden = false
  const box = byId('peer-content')
  const view = JSON.stringify([pending, peerList, peerMessage])
  if (box.dataset.view === view) return
  box.dataset.view = view
  box.replaceChildren()
  function line(text, tag = 'p') {
    const row = document.createElement(tag)
    row.textContent = text
    box.append(row)
    return row
  }
  function button(text, action, fields, secondary = false) {
    const node = line(text, 'button')
    node.type = 'button'
    if (secondary) node.className = 'link'
    node.onclick = () => peerRequest(action, fields)
    return node
  }
  if (pending?.phase === 'requested') peerMessage = ''
  if (peerMessage) line(peerMessage).setAttribute('role','status')
  if (pending) {
    const send = pending.direction === 'send'
    const id = center ? {id:pending.id} : {id:pending.id, choice:pending.choice}
    const phases = {
      prepared: 'Проверьте файл и компьютер. Для передачи нужно разовое согласие на втором компьютере.',
      waiting: 'Запрос отправлен. Подтвердите его в окне SCC на втором компьютере в течение двух минут.',
      channel: 'Открываем защищённое соединение…',
      staged: 'Проверяем содержимое перед сохранением…',
      publishing: 'Ждём подтверждения записи. Не повторяйте отправку.',
      written: 'Файл записан и прочитан на устройстве. Статус других копий смотрите отдельно в панели.',
      saved: 'Центр сохранил файл и проверил содержимое.',
      cancelled: 'Разрешение больше не действует.',
      decline: 'На устройстве отклонили запрос.',
      expired: 'Время запроса истекло. Проверьте копии перед новой передачей.',
      failed: 'Передача не подтверждена. Проверьте соединение и права на папку. Обычная синхронизация доступна отдельно.',
      unknown: 'Нет подтверждения записи. Проверьте файл на устройстве перед повтором.'
    }
    line(pending.filename + ' · ' + pending.size.toLocaleString('ru-RU') + ' байт', 'strong')
    line('SHA-256 · ' + pending.sha256, 'small')
    if (center) {
      line((send ? 'Запись на ' : 'Получение с ') + pending.name + ' · ' + pending.device.slice(0,7))
      line((send ? 'Общая папка · ' : 'Сохранить в · ') + pending.directory)
      line(phases[pending.phase] || 'Обновляем состояние…').setAttribute('role','status')
      if (pending.phase === 'prepared') button('Запросить разовую передачу', 'confirm', id)
      if (pending.phase !== 'publishing') {
        const active = ['prepared','waiting','channel','staged'].includes(pending.phase)
        button(active ? 'Отменить передачу' : 'Готово', 'cancel', id, true)
      }
    } else {
      line('Папка на этом компьютере · ' + pending.directory)
      line(send ? 'Центр просит добавить файл в эту папку. Syncthing может передать его участникам. Существующий файл не заменится.'
        : 'Центр просит прочитать эту версию и получить отдельную копию. Разрешение действует и для файла, исключённого из синхронизации.')
      button(send ? 'Разрешить одну запись' : 'Передать эту версию', 'allow', id)
      button('Отказать', 'deny', id, true)
    }
  } else if (peerList && center) {
    const {name, files, operation, peer_device, directory} = peerList
    line(name + ' · ' + peer_device.slice(0,7) + ' · ' + directory, 'strong')
    line('Последняя связь · ' + new Date(peerList.observed_at).toLocaleString('ru-RU'))
    line('Доступа к записи или скачиванию пока нет. Потребуется согласие на один файл.')
    line('Поддерживаются фото, PDF и TXT в корне папки до 15 МиБ. Обычный обмен через Syncthing работает отдельно.')
    button('Отправить файл на устройство', 'send', {operation})
    if (files.length) {
      line('Список устройства · ' + new Date(peerList.scan_at).toLocaleString('ru-RU'))
      const list = line('', 'select')
      list.setAttribute('aria-label','Проверенные файлы устройства')
      for (const f of files) list.add(new Option(f.filename + ' · ' + f.size.toLocaleString('ru-RU') + ' байт'))
      const fetchButton = button('Получить копию в другую папку', 'fetch')
      fetchButton.onclick = () => {
        const {filename, sha256} = files[list.selectedIndex]
        peerRequest('fetch', {operation, filename, sha256})
      }
    } else line('Нет доступных файлов со свежим результатом проверки.')
    button('Обновить список', 'list', {operation}, true)
    button('Закрыть список', 'close', {}, true)
  } else button('Закрыть сообщение', 'close', {}, true)
}

async function peerRequest(action, fields) {
  if (peerBusy) return
  if (action === 'close') { hidePeer(); return }
  peerBusy = true
  for (const button of document.querySelectorAll('[data-peer-list]')) button.disabled = true
  const version = ++peerVersion
  const box = byId('peer-content')
  const host = byId('peer-transfer')
  host.hidden = false
  delete box.dataset.view
  box.textContent = action === 'fetch' ? 'Выберите другую папку для сохранения…' :
    action === 'send' ? 'Выберите файл для отправки…' : 'Проверяем запрос…'
  peerMessage = ''
  try {
    const response = await fetch('/_desktop/peer/' + action, {
      method:'POST', redirect:'error', body:JSON.stringify(fields),
      headers:{'X-SCC-Setup':key, 'X-CSRF-Token':csrf || '', 'Content-Type':'application/json'}
    })
    const result = await response.json()
    if (version !== peerVersion) return
    if (!response.ok) {
      const messages = {
        file_exists:'Файл с таким именем уже существует. Выберите другую папку или новое имя.',
        insufficient_space:'Недостаточно места для сохранения.',
        unsupported_file:'Проверьте формат и размер файла. Нужны фото, PDF или TXT до 15 МиБ.',
        source_offline:'Свежей связи с устройством нет. Откройте на нём SCC и проверьте сеть.',
        source_window_required:'На втором компьютере запустите настольное приложение SCC. Обновите список после подключения.',
        shared_destination:'Выберите отдельную папку вне синхронизации, чтобы копия не попала к другим участникам.',
        transfer_busy:'Уже есть запрос на передачу. Завершите его или отмените.'
      }
      peerMessage = messages[result.detail] || 'Передача не подтверждена. Проверьте доступ и состояние файла. Обычный обмен доступен отдельно.'
    } else if (action === 'list') peerList = result
    else if (action === 'allow') peerMessage = result.phase === 'saved' ? 'Центр подтвердил сохранение файла.' : 'Файл добавлен в эту папку и проверен.'
    else if (action === 'deny') peerMessage = 'Вы отклонили разовый запрос.'
    else if (action === 'cancel') peerList = null
  } catch {
    if (version === peerVersion) peerMessage = 'Ответ не получен. Перед повтором проверьте папку и историю копий.'
  } finally {
    peerBusy = false
    if (version === peerVersion) {
      try { await loadShare() } catch { hidePeer(); warn(Error('Проверьте соединение и войдите в SCC заново.')) }
      if (!host.hidden) host.scrollIntoView({block:'nearest'})
    }
  }
}

function drawShare(data) {
  const {phase, peer, path, mode, label, target, others = []} = data
  const center = currentStage === 'ready'
  const idle = phase === 'idle'
  const available = canShare && byId('share-agent').options.length
  document.querySelector('[data-share=start]').disabled = !byId('share-agent').value
  const done = ['verified','declined','expired','cancelled','changed'].includes(phase)
  if (data.operation !== shareState?.operation || phase !== shareState?.phase)
    byId('control-files').checked = false
  byId('control-option').hidden = !(center ? idle : phase === 'selected' && data.control_requested)
  drawPause(data.pauses || [])
  const controls = data.controls || []
  byId('file-controls').hidden = !controls.length
  drawPeer(data)
  const rows = byId('controlled-folders')
  const signature = JSON.stringify(controls)
  if (rows.dataset.controls !== signature) {
    rows.dataset.controls = signature
    rows.replaceChildren(...controls.map(item => {
      const row = document.createElement('div')
      const stop = document.createElement('button')
      stop.className = 'link'
      stop.textContent = 'Отключить контроль · ' + item.label
      stop.onclick = () => shareRequest('stop-control', {operation:item.operation}).catch(warn)
      if (inWindow && center && item.active) {
        const peer = document.createElement('button')
        peer.type = 'button'
        peer.dataset.peerList = ''
        peer.textContent = 'Разовая передача · ' + item.label
        peer.onclick = () => peerRequest('list', {operation:item.operation})
        row.append(peer)
      }
      row.append(stop)
      if (!item.active) row.append(' Ожидаем привязку копии')
      return row
    }))
  }
  for (const button of rows.querySelectorAll('[data-peer-list]')) button.disabled = peerBusy || !!data.direct
  shareState = data
  byId('sharing').hidden = idle && (!center || !available)
  byId('share-heading').textContent = idle ? 'Обмен папкой' : label + ' · ' + peer + ' · ' + data.peer_id
  byId('share-select').hidden = !idle
  byId('share-info').textContent = !center && phase === 'declined' ? 'Вы отклонили запрос.' : phaseText[phase]
  const notes = []
  if (path) notes.push('Здесь — ' + path)
  if (center && data.control_requested && (data.confirmation || phase === 'verified')) {
    notes.push(data.control_agreed ? 'Согласована проверка версий файлов на обоих компьютерах.' : 'Разрешён только обмен. Новая проверка версий не включится.')
  }
  if (data.suggestion) notes.push('Свободное место для новой папки — ' + data.suggestion + '. Можно выбрать другой каталог.')
  if (!idle && !done) {
    notes.push(mode === 'sendonly' ? 'Центр только отправляет файлы.' : 'Изменения и удаления передаются в обе стороны.')
    if (target === 'nonempty') notes.push((center ? 'На втором компьютере' : 'Здесь') + ' уже есть файлы. Содержимое папок объединится. Возможны конфликты.')
    if (others.length) notes.push('В обмене уже участвуют другие устройства. Им будут доступны файлы папки. ' + others.join(', '))
    if (center && data.confirmation) {
      notes.push('Здесь нужно ' + (data.steps.length ? data.steps.map(s => actions[s]).join(', ') : 'проверить настройки') + '.')
      notes.push('На втором компьютере нужно ' + (data.peer_steps.length ? data.peer_steps.map(s => actions[s]).join(', ') : 'проверить настройки') + '.')
    }
    notes.push('До истечения запроса ' + data.expires + ' с.')
  }
  if (['cancelled','expired','declined','changed'].includes(phase)) notes.push('Уже применённые изменения сохраняются.')
  byId('share-notes').textContent = notes.join('\n')
  const buttons = center ? idle ? ['start'] : done ? ['cancel'] : data.confirmation ? ['apply','cancel'] : ['cancel']
    : done || idle ? [] : ['offered','selected'].includes(phase) ? [phase === 'offered' ? 'choose' : 'allow','decline'] : ['decline']
  if (!center && phase === 'offered' && data.suggestion) buttons.unshift('create')
  byId('share-apply').textContent = phase === 'pending' ? 'Проверить и продолжить' : 'Подтвердить обмен'
  byId('share-cancel').textContent = done ? 'Готово' : 'Отменить запрос'
  document.querySelectorAll('[data-share]').forEach(button => { button.hidden = !buttons.includes(button.dataset.share) })
}
async function shareRequest(action, data) {
  const version = ++shareVersion
  const headers = {'X-SCC-Setup': key || '', 'X-CSRF-Token': csrf || '', 'Content-Type':'application/json'}
  if (inWindow && (action === 'choose' || (action === 'start' && !data.folder))) {
    const response = await fetch('share/picker', {
      method:'POST', redirect:'error', headers, body:JSON.stringify(data)
    })
    const ticket = response.ok && await response.json()
    if (!ticket || ticket.v !== 1 || ticket.action !== 'pick' || ticket.purpose !== 'folder' ||
        !/^[a-f0-9]{32}$/.test(ticket.id) || version !== shareVersion)
      throw Error('Запрос выбора папки недоступен. Проверьте связь и повторите выбор.')
    headers['X-SCC-Picker'] = ticket.id
  }
  const response = await fetch('share/' + action, {
    method: data ? 'POST' : 'GET', redirect:'error', headers,
    body: data ? JSON.stringify(data) : undefined
  })
  if (!response.ok) throw Error('Запрос не выполнен. Проверьте связь и выберите доступную папку вне системных каталогов и других папок Syncthing.')
  const result = await response.json()
  if (version === shareVersion) drawShare(result)
}
async function loadShare() {
  if (!sharing) await shareRequest('status')
}
async function shareAction(action) {
  if (busy || !shareState || (sharing && action !== 'cancel')) return
  const {operation, choice, confirmation} = shareState
  const data = action === 'start' ? {agent:byId('share-agent').value} : {operation}
  if (action === 'allow') data.choice = choice
  if (['start','allow'].includes(action) && !byId('control-option').hidden && byId('control-files').checked) data.control = true
  if (action === 'apply') data.confirmation = confirmation
  sharing = true
  byId('notice').textContent = ''
  if (action === 'apply') drawShare({...shareState, phase:'applying', confirmation:null})
  byId('share-buttons').disabled = action !== 'apply'
  byId('share-info').textContent = ['start','choose'].includes(action) ? 'Выберите папку в системном окне…' : 'Проверяем состояние…'
  try {
    await shareRequest(action, data)
  } catch (error) {
    warn(error)
  } finally {
    byId('share-buttons').disabled = sharing = false
    await refresh()
  }
}
byId('share-agent').onchange = () => {
  byId('control-files').checked = false
  document.querySelector('[data-share=start]').disabled = !byId('share-agent').value
}
document.querySelectorAll('[data-share]').forEach(button => {
  button.onclick = () => shareAction(button.dataset.share)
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
  await loadShare()
  peers(agents)
  if (shareState) drawShare(shareState)
  const rows = agents.map(agent => {
    const row = document.createElement('div')
    const status = agent.status !== 'online' ? 'Нет связи' : agent.observation_fresh ? 'На связи' : 'Нет свежих данных'
    const source = agent.folders.some(folder => folder.allow_files)
    const transfer = source ? 'Доступ к файлам проверяется в панели' : 'Веб-доступ к файлам отключён'
    row.textContent = agent.display_name + ' · ' + status + ' · ' + transfer
    return row
  })
  box.replaceChildren(...rows)
  box.hidden = !rows.length
}
let copyRevision = 0
function clearCopies(message = '') {
  copyRevision++
  byId('updates').hidden = true
  byId('build-info').textContent = ''
  byId('copy-list').textContent = ''
  byId('copy-status').textContent = message
  byId('backup').hidden = true
}
byId('recovery').ontoggle = async () => {
  byId('restore-password').value = ''
  byId('restore').hidden = true
  if (!byId('recovery').open) return
  const info = byId('recovery-info')
  info.textContent = 'Проверяем копии…'
  try {
    const response = await fetch('recovery/list', {headers: {'X-SCC-Setup': key}})
    if (!response.ok) throw Error()
    const {copies, postgres} = await response.json()
    const menu = byId('restore-copy')
    menu.replaceChildren()
    const notes = []
    for (const copy of copies) {
      const label = new Date(copy.created).toLocaleString('ru-RU') +
        (copy.kind === 'manual' ? ' · по запросу' : ' · до обновления')
      if (copy.compatible) menu.add(new Option(label, JSON.stringify(copy)))
      else notes.push(label + ' — повреждена или несовместима.')
    }
    info.textContent = [menu.length ? 'Совместимые копии для PostgreSQL ' + postgres :
      'Нет доступных совместимых копий.', ...notes].join(' ')
    byId('restore').hidden = !menu.length
  } catch {
    info.textContent = 'Не удалось получить копии. Для работающего центра войдите как владелец.'
  }
}
byId('cancel-restore').onclick = () => { byId('recovery').open = false }
byId('restore').onsubmit = async event => {
  event.preventDefault()
  if (busy) return
  busy = true
  cancelRead()
  const {kind, sha256} = JSON.parse(byId('restore-copy').value)
  const password = byId('restore-password').value
  byId('recovery').open = false
  try {
    const response = await fetch('recovery/apply', {
      method: 'POST', signal: AbortSignal.timeout(10000),
      headers: {'Content-Type': 'application/json', 'X-SCC-Setup': key, 'X-CSRF-Token': csrf || ''},
      body: JSON.stringify({kind, sha256, password, confirm: true})
    })
    if (!response.ok) throw Error('Запрос отклонён. Откройте список копий заново.')
  } catch (error) {
    warn(error)
  } finally {
    busy = false
    await refresh()
  }
}
async function readCopies() {
  if (currentStage !== 'ready' || !byId('maintenance').open || busy) return
  const id = ++copyRevision
  if (!csrf) {
    clearCopies('Войдите в панель как владелец, затем вернитесь к мастеру.')
    return
  }
  try {
    const response = await fetch('maintenance', {
      headers: {'X-SCC-Setup': key || ''}, signal: AbortSignal.timeout(10000)
    })
    if (!response.ok) throw Error()
    const info = await response.json()
    if (id !== copyRevision || currentStage !== 'ready') return
    if (!info.database_ready || !info.worker_alive || !info.alerts_alive) throw Error()
    byId('build-info').textContent = 'SCC ' + info.version + ' · сборка ' + info.build.slice(0, 12) +
      '\nPostgreSQL ' + info.postgres + ' доступна. Службы расписаний и уведомлений запущены.' +
      (info.bundled_syncthing ? '\nВ комплект входит Syncthing ' + info.bundled_syncthing + '.' : '')
    const labels = {update: 'До обновления', manual: 'По запросу'}
    byId('copy-list').textContent = Object.entries(info.copies).map(([kind, date]) =>
      labels[kind] + ' · ' + (date ? new Date(date).toLocaleString('ru-RU') : 'копия недоступна')
    ).join('\n') || 'На этом компьютере пока нет копий.'
    byId('copy-status').textContent = info.queued ?
      'Копия запланирована. SCC создаст её при следующем запуске центра до открытия базы.' : ''
    byId('backup').hidden = info.queued
    byId('updates').hidden = false
  } catch {
    if (id === copyRevision) clearCopies('Состояние не подтверждено. Повторяем проверку.')
  }
}
byId('maintenance').ontoggle = () => {
  clearCopies()
  if (byId('maintenance').open && currentStage === 'ready') {
    if (csrf) readCopies()
    else if (!busy) refresh()
  }
}
let checkedUpdate
async function sendUpdate(apply) {
  const input = byId('update-file')
  const file = input.files[0]
  if (!file || busy || !csrf || (apply && checkedUpdate?.file !== file)) return
  const headers = {'X-SCC-Setup': key, 'X-CSRF-Token': csrf}
  if (apply) headers['X-SCC-Build'] = checkedUpdate.build
  checkedUpdate = null
  const info = byId('update-info')
  byId('update-confirm').hidden = true
  input.disabled = busy = true
  cancelRead()
  info.textContent = apply ? 'Готовим обновление…' : 'Проверяем подпись, совместимость и файлы…'
  try {
    const response = await fetch('update/' + (apply ? 'apply' : 'check'), {
      method: 'POST', headers, body: file, signal: AbortSignal.timeout(240000)
    })
    if (response.status === 507) throw Error('Недостаточно места для второй сборки и копии базы.')
    if (!response.ok) throw Error('Обновление отклонено. Нужен целый совместимый пакет доверенного издателя и вход владельца.')
    if (apply) {
      input.value = ''
      info.textContent = 'Дождитесь открытия мастера. Если связь оборвалась, запустите SCC повторно.'
    } else {
      const result = await response.json()
      checkedUpdate = {file, build: result.build}
      info.textContent = 'Подпись и совместимость проверены. ' + result.platform + ' ' + result.arch +
        ' · ' + result.postgres + '\nСейчас №' + result.previous + ' · ' + result.current.slice(0, 12) +
        '\nПосле обновления SCC ' + result.version + ' №' + result.sequence + ' · ' + result.build.slice(0, 12)
      byId('update-confirm').hidden = false
    }
  } catch (error) {
    input.value = ''
    info.textContent = error instanceof TypeError ? 'Связь прервана. Откройте SCC для проверки.' : error.message
  } finally {
    input.disabled = busy = false
    await refresh()
  }
}
byId('update-file').onchange = () => sendUpdate(false)
byId('install-update').onclick = () => sendUpdate(true)
byId('cancel-update').onclick = () => {
  checkedUpdate = null
  byId('update-file').value = byId('update-info').textContent = ''
  byId('update-confirm').hidden = true
}
byId('backup').onclick = async () => {
  if (!csrf || busy || currentStage !== 'ready') return
  busy = true
  cancelRead()
  clearCopies('Проверяем запрос…')
  try {
    const response = await fetch('maintenance/backup', {
      method: 'POST', signal: AbortSignal.timeout(10000),
      headers: {'X-SCC-Setup': key || '', 'X-CSRF-Token': csrf}
    })
    if (!response.ok) throw Error()
  } catch {
    warn(Error('Ответ на запрос копии не подтверждён. Сверьте состояние в мастере.'))
  } finally {
    busy = false
    await refresh()
  }
}
async function ownerPanel(enabled) {
  const session = await fetch('/api/auth/me')
  if (currentStage !== 'ready') return
  if (!session.ok) {
    csrf = null
    hidePeer()
    clearCopies('Войдите в панель как владелец, затем вернитесь к мастеру.')
    if (!enabled) return
    shareVersion++
    byId('sharing').hidden = true
    byId('file-controls').hidden = true
    currentProof = null
    byId('observers').hidden = true
    lanButtons(['invite', 'login'])
    lanText('Другие компьютеры', 'Для приглашения потребуется войти в центр.')
    return
  }
  const identity = await session.json()
  if (identity.user?.role === 'operator') {
    location.replace('/#/overview')
    return
  }
  if (currentStage !== 'ready') return
  csrf = identity.csrf_token
  readCopies()
  if (!enabled) return
  const info = await lanRequest('status')
  if (currentStage !== 'ready') return
  byId('auth').hidden = true
  currentProof = info.proof
  byId('observers').hidden = true
  if (info.expires) byId("sharing").hidden = true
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
function renderDeviceSummary(data) {
  byId('device-summary').hidden = !data
  if (!data) return
  byId('device-title').textContent = data.center ? 'Привязанный центр · ' + data.center : 'Центр ещё не подтверждён'
  const contact = data.contact ? new Date(data.contact).toLocaleString('ru-RU') : 'пока не подтверждён'
  byId('device-contact').textContent = 'Последний подтверждённый контакт — ' + contact
  byId('device-access').textContent = (data.fresh ? 'Работает наблюдение.' : 'Нет свежей проверки. Показан сохранённый список.') +
    ' Отдельно разрешайте управление паузой и проверку файлов. Подключение не даёт права на скачивание.'
  const rows = data.folders.map(name => {
    const item = document.createElement('li')
    item.textContent = name
    return item
  })
  byId('device-folders').replaceChildren(...rows)
}
function renderLan(stage, enabled, link, proof, error) {
  const entering = stage !== currentStage
  currentStage = stage
  byId('maintenance').hidden = stage !== 'ready'
  if (stage !== 'ready') clearCopies()
  if (stage === 'ready' && !enabled && byId('maintenance').open) ownerPanel(false).catch(warn)
  byId('pairing').hidden = !enabled || !['ready','invitation','verify','paired'].includes(stage)
  if (entering || byId('pairing').hidden) {
    hidePeer()
    shareVersion++
    byId('sharing').hidden = true
  }
  if (byId('pairing').hidden) return
  if (entering) {
    lanButtons([])
    byId('auth').hidden = byId('found').hidden = byId('observers').hidden = true
    byId('join').hidden = stage !== 'invitation'
  }
  if (stage === 'ready') {
    ownerPanel(true).catch(warn)
  } else if (stage === 'invitation') {
    lanText('Поиск центра', error ? pairingError : 'Можно выбрать найденный центр или ввести код вручную.')
    lanButtons(['find'])
    if (entering) findCenters().catch(warn)
  } else if (stage === 'verify') {
    currentProof = proof
    lanText('Код проверки', 'После подтверждения центр увидит имя этого компьютера и состояние его папок.', proof)
    lanButtons(['confirm','decline'])
  } else if (stage === 'paired') {
    loadShare().then(() => {
      if (link !== 'online') byId('sharing').hidden = true
    }).catch(warn)
    const statuses = {
      waiting: 'Ожидаем подтверждения владельца',
      connecting: 'Устанавливаем соединение',
      online: 'Связь установлена',
      offline: 'Нет связи. Ищем тот же центр в сети.',
      denied: 'Приглашение недействительно или доступ отозван',
      duplicate: 'Устройство уже зарегистрировано',
      source_error: 'Центр доступен. Проверьте локальный Syncthing.'
    }
    lanText(statuses[link], link === 'online' ? (inWindow ? 'Наблюдение работает в фоне.' : 'Наблюдение работает. Эту вкладку можно закрыть.') : 'Состояние синхронизации пока не подтверждено.', link === 'waiting' && proof ? proof : '')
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
  if (action === 'login' || (action === 'invite' && !csrf)) {
    byId('auth-submit').textContent = action === 'login' ? 'Войти' : 'Войти и пригласить'
    byId('auth-submit').dataset.next = action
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
    if (!response.ok) throw Error('Не удалось войти. Проверьте имя и пароль.')
    const identity = await response.json()
    if (identity.user?.role === 'operator') {
      location.replace('/#/overview')
      return
    }
    csrf = identity.csrf_token
    byId('auth').hidden = true
    if (byId('auth-submit').dataset.next === 'login') await refresh()
    else await linkAction('invite')
  } catch (error) { warn(error) }
}
refresh()
