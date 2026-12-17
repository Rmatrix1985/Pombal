/**
 * Resumo semanal do movimento dos pombos, enviado por email todas as segundas de manhã.
 * Lê as folhas das câmaras (Xadrez.gs) e compara cada dia e cada noite com o normal das últimas semanas:
 * 🟢 Calmo / ⚪ Normal / 🔴 Agitado. Os dias em que a câmara falhou aparecem como «incompleto».
 * Usa a mesma regra do cartão «Resumo da semana» da página pombal1-xadrez.html.
 *
 * Para ligar: correr uma vez instalarResumoSemanal(). Para testar já: correr enviarResumoSemanal().
 */
const RESUMO_FUNCAO_ENVIAR = 'enviarResumoSemanal';
const RESUMO_HORA_ENVIO = 8;                     // segunda-feira às 8h
const RESUMO_DIAS_NA_SEMANA = 7;
const RESUMO_DIAS_PARA_O_NORMAL = 28;
const RESUMO_MINIMO_DIAS_PARA_O_NORMAL = 3;
const RESUMO_HORAS_PARA_DIA_COMPLETO = 20;
const RESUMO_HORAS_PARA_NOITE_COMPLETA = 6;
const RESUMO_HORA_INICIO_NOITE = 22;
const RESUMO_HORA_FIM_NOITE = 6;
const RESUMO_RAZAO_DIA_AGITADO = 1.25;
const RESUMO_RAZAO_DIA_CALMO = 0.75;
const RESUMO_RAZAO_NOITE_AGITADA = 1.5;          // noites mexidas podem ser rato, gato ou ave de rapina
const RESUMO_NOMES_DIAS = ['domingo', 'segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado'];
const RESUMO_NOMES_ZONAS = { xadrez: 'Xadrez (pombal 1)', meio: 'Pombal do meio (pombal 2)' };
const RESUMO_ESTADO = { CALMO: '🟢 Calmo', NORMAL: '⚪ Normal', AGITADO: '🔴 Agitado',
  INCOMPLETO: '⚠️ Incompleto', SEM_DADOS: '— Sem dados', A_APRENDER: 'A aprender' };
const RESUMO_COLUNAS_LIDAS = 4;                  // Dia, Hora, Atividade, Imagens
// Até 17/12 a câmara do meio às vezes mandava cada imagem repetida (até ~76 000 por hora em vez de 7200).
// As cópias contavam como «sem movimento»; aqui desfaz-se esse efeito nos blocos antigos.
const RESUMO_IMAGENS_ESPERADAS = 2 * 60 * 60;
const RESUMO_TOLERANCIA_IMAGENS = 1.1;

// ── Datas (texto «aaaa-mm-dd», sempre na hora de Lisboa) ──────────
function resumoHoje_() {
  return Utilities.formatDate(new Date(), XADREZ_FUSO_HORARIO, 'yyyy-MM-dd');
}

function resumoDiaAnterior_(dia, dias) {
  const [ano, mes, diaDoMes] = dia.split('-').map(Number);
  return Utilities.formatDate(new Date(Date.UTC(ano, mes - 1, diaDoMes - dias)), 'UTC', 'yyyy-MM-dd');
}

function resumoNomeDia_(dia) {
  const [ano, mes, diaDoMes] = dia.split('-').map(Number);
  const semana = RESUMO_NOMES_DIAS[new Date(Date.UTC(ano, mes - 1, diaDoMes)).getUTCDay()];
  return `${semana} ${String(diaDoMes).padStart(2, '0')}/${String(mes).padStart(2, '0')}`;
}

// ── Leitura e contas ─────────────────────────────────────────
function resumoLerBlocos_(nomeZona) {
  const folha = xadrezObterFolha_(xadrezObterZona_(nomeZona));
  const ultimaLinha = folha.getLastRow();
  if (ultimaLinha < 2) return [];
  return folha.getRange(2, 1, ultimaLinha - 1, RESUMO_COLUNAS_LIDAS).getDisplayValues()
    .map(([dia, hora, atividade, imagens]) => ({
      dia: String(dia).trim(),
      hora: Number(String(hora).split(':')[0]),
      atividade: Number(String(atividade).replace(',', '.')),
      imagens: Number(imagens)
    }))
    .filter(bloco => /^\d{4}-\d{2}-\d{2}$/.test(bloco.dia) && Number.isInteger(bloco.hora)
      && Number.isFinite(bloco.atividade) && bloco.imagens > 0)
    .map(resumoCorrigirCopias_);
}

function resumoCorrigirCopias_(bloco) {
  if (bloco.imagens <= RESUMO_IMAGENS_ESPERADAS * RESUMO_TOLERANCIA_IMAGENS) return bloco;
  return { ...bloco, atividade: bloco.atividade * bloco.imagens / RESUMO_IMAGENS_ESPERADAS, imagens: RESUMO_IMAGENS_ESPERADAS };
}

function resumoMediaPonderada_(blocos) {
  const imagens = blocos.reduce((soma, bloco) => soma + bloco.imagens, 0);
  if (!imagens) return null;
  return blocos.reduce((soma, bloco) => soma + bloco.atividade * bloco.imagens, 0) / imagens;
}

function resumoMediana_(valores) {
  const ordenados = [...valores].sort((a, b) => a - b);
  const meio = Math.floor(ordenados.length / 2);
  return ordenados.length % 2 ? ordenados[meio] : (ordenados[meio - 1] + ordenados[meio]) / 2;
}

function resumoBlocosDoDia_(blocos, dia) {
  return blocos.filter(bloco => bloco.dia === dia);
}

// A noite de um dia: das 22h da véspera às 6h desse dia
function resumoBlocosDaNoite_(blocos, dia) {
  const vespera = resumoDiaAnterior_(dia, 1);
  return blocos.filter(bloco => (bloco.dia === vespera && bloco.hora >= RESUMO_HORA_INICIO_NOITE)
    || (bloco.dia === dia && bloco.hora < RESUMO_HORA_FIM_NOITE));
}

function resumoHorasDistintas_(blocos) {
  return new Set(blocos.map(bloco => `${bloco.dia} ${bloco.hora}`)).size;
}

function resumoNormal_(blocos, ultimoDia, escolherBlocos, horasMinimas) {
  const valores = Array.from({ length: RESUMO_DIAS_PARA_O_NORMAL }, (_, indice) => resumoDiaAnterior_(ultimoDia, indice))
    .map(dia => escolherBlocos(blocos, dia))
    .filter(blocosDoPeriodo => resumoHorasDistintas_(blocosDoPeriodo) >= horasMinimas)
    .map(resumoMediaPonderada_);
  return valores.length >= RESUMO_MINIMO_DIAS_PARA_O_NORMAL ? resumoMediana_(valores) : null;
}

function resumoClassificarDia_(blocos, dia, normal) {
  const blocosDoDia = resumoBlocosDoDia_(blocos, dia);
  const atividade = resumoMediaPonderada_(blocosDoDia);
  if (atividade === null) return { dia, estado: RESUMO_ESTADO.SEM_DADOS, razao: null };
  if (resumoHorasDistintas_(blocosDoDia) < RESUMO_HORAS_PARA_DIA_COMPLETO) return { dia, estado: RESUMO_ESTADO.INCOMPLETO, razao: null };
  if (!normal) return { dia, estado: RESUMO_ESTADO.A_APRENDER, razao: null };
  const razao = atividade / normal;
  if (razao >= RESUMO_RAZAO_DIA_AGITADO) return { dia, estado: RESUMO_ESTADO.AGITADO, razao };
  if (razao <= RESUMO_RAZAO_DIA_CALMO) return { dia, estado: RESUMO_ESTADO.CALMO, razao };
  return { dia, estado: RESUMO_ESTADO.NORMAL, razao };
}

function resumoNoitesAgitadas_(blocos, dias, normalNoite) {
  if (!normalNoite) return [];
  return dias.filter(dia => {
    const blocosDaNoite = resumoBlocosDaNoite_(blocos, dia);
    if (resumoHorasDistintas_(blocosDaNoite) < RESUMO_HORAS_PARA_NOITE_COMPLETA) return false;
    return resumoMediaPonderada_(blocosDaNoite) / normalNoite >= RESUMO_RAZAO_NOITE_AGITADA;
  });
}

function resumoDaZona_(nomeZona, dias) {
  const blocos = resumoLerBlocos_(nomeZona);
  const ultimoDia = dias[dias.length - 1];
  const normalDia = resumoNormal_(blocos, ultimoDia, resumoBlocosDoDia_, RESUMO_HORAS_PARA_DIA_COMPLETO);
  const normalNoite = resumoNormal_(blocos, ultimoDia, resumoBlocosDaNoite_, RESUMO_HORAS_PARA_NOITE_COMPLETA);
  const porDia = dias.map(dia => resumoClassificarDia_(blocos, dia, normalDia));
  const comparados = porDia.filter(item => item.razao !== null);
  return {
    nomeZona,
    porDia,
    maisAgitado: comparados.length ? comparados.reduce((a, b) => (b.razao > a.razao ? b : a)) : null,
    maisCalmo: comparados.length ? comparados.reduce((a, b) => (b.razao < a.razao ? b : a)) : null,
    falhas: porDia.filter(item => item.estado === RESUMO_ESTADO.INCOMPLETO || item.estado === RESUMO_ESTADO.SEM_DADOS),
    noitesAgitadas: resumoNoitesAgitadas_(blocos, dias, normalNoite)
  };
}

// ── Email ────────────────────────────────────────────────────
function resumoLinhasDaZona_(zona) {
  const nome = RESUMO_NOMES_ZONAS[zona.nomeZona];
  const linhas = [];
  if (zona.maisAgitado) linhas.push(`<b>${nome}</b>: dia mais agitado ${resumoNomeDia_(zona.maisAgitado.dia)}, mais calmo ${resumoNomeDia_(zona.maisCalmo.dia)}.`);
  if (zona.noitesAgitadas.length) {
    linhas.push(`🌙 <b>${nome}</b>: noite(s) com movimento fora do normal: ${zona.noitesAgitadas.map(resumoNomeDia_).join(', ')}. Vale a pena ver a câmara dessas noites.`);
  }
  if (zona.falhas.length) linhas.push(`⚠️ <b>${nome}</b>: câmara com falhas em ${zona.falhas.map(item => resumoNomeDia_(item.dia)).join(', ')}.`);
  return linhas;
}

function resumoMontarHtml_(dias, zonas) {
  const cabecalho = `<tr><th align="left">Dia</th>${zonas.map(zona => `<th align="left">${RESUMO_NOMES_ZONAS[zona.nomeZona]}</th>`).join('')}</tr>`;
  const linhasTabela = dias.map((dia, indice) =>
    `<tr><td>${resumoNomeDia_(dia)}</td>${zonas.map(zona => `<td>${zona.porDia[indice].estado}</td>`).join('')}</tr>`).join('');
  const destaques = zonas.flatMap(resumoLinhasDaZona_).map(linha => `<li>${linha}</li>`).join('');
  return `<p>Resumo do movimento dos pombos de ${resumoNomeDia_(dias[0])} a ${resumoNomeDia_(dias[dias.length - 1])}, ` +
    `comparado com o normal das últimas 4 semanas.</p>` +
    `<table cellpadding="6" style="border-collapse:collapse">${cabecalho}${linhasTabela}</table>` +
    (destaques ? `<ul>${destaques}</ul>` : '') +
    '<p>Ver em detalhe: <a href="https://rmatrix1985.github.io/Pombal/pombal-semana.html">Semana no pombal</a></p>';
}

function enviarResumoSemanal() {
  const ontem = resumoDiaAnterior_(resumoHoje_(), 1);
  const dias = Array.from({ length: RESUMO_DIAS_NA_SEMANA }, (_, indice) => resumoDiaAnterior_(ontem, RESUMO_DIAS_NA_SEMANA - 1 - indice));
  const zonas = Object.keys(XADREZ_ZONAS).map(nomeZona => resumoDaZona_(nomeZona, dias));
  const html = resumoMontarHtml_(dias, zonas);
  MailApp.sendEmail({
    to: Session.getEffectiveUser().getEmail(),
    subject: `🐦 Pombal: resumo da semana (${resumoNomeDia_(dias[0])} a ${resumoNomeDia_(dias[dias.length - 1])})`,
    htmlBody: html,
    body: html.replace(/<[^>]+>/g, ' ')
  });
}

function instalarResumoSemanal() {
  ScriptApp.getProjectTriggers()
    .filter(acionador => acionador.getHandlerFunction() === RESUMO_FUNCAO_ENVIAR)
    .forEach(acionador => ScriptApp.deleteTrigger(acionador));
  ScriptApp.newTrigger(RESUMO_FUNCAO_ENVIAR).timeBased()
    .onWeekDay(ScriptApp.WeekDay.MONDAY).atHour(RESUMO_HORA_ENVIO).inTimezone(XADREZ_FUSO_HORARIO).create();
}
