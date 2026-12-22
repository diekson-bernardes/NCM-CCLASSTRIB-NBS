/* Casca do layout padrao NTW: linhas finas de fundo e troca de tema.
   Nenhuma animacao - as curvas sao desenhadas uma unica vez. */
(function () {
  "use strict";

  // Curvas em S repetidas, conforme o molde da skill layout-padrao-ntw.
  document.querySelectorAll("svg[data-lines]").forEach(function (svg) {
    var total = +svg.dataset.lines;
    var passo = +svg.dataset.step;
    var desenho = "";
    for (var i = 0; i < total; i++) {
      var o = i * passo;
      desenho += '<path vector-effect="non-scaling-stroke" stroke-width="0.8" d="M' +
        (-80 + o) + ' -10C' + (170 + o) + ' 120 ' + (-40 + o) + ' 300 ' +
        (110 + o) + ' 390S' + (300 + o) + ' 520 ' + (420 + o) + ' 610"/>';
    }
    svg.innerHTML = desenho;
  });

  // Com muitas rotinas liberadas as abas passam da largura da tela; a aba da
  // tela aberta e trazida para a vista.
  var abaAtual = document.querySelector('.tabs a[aria-current="page"]');
  if (abaAtual) { abaAtual.scrollIntoView({ block: "nearest", inline: "nearest" }); }

  // A escolha de tema vale para o site todo (sao varias paginas), por isso fica
  // no localStorage; sem escolha, quem decide e o sistema operacional.
  var botao = document.getElementById("tema");
  if (!botao) return;

  botao.addEventListener("click", function () {
    var raiz = document.documentElement;
    var escuro = raiz.dataset.theme
      ? raiz.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    var novo = escuro ? "light" : "dark";
    raiz.dataset.theme = novo;
    try { localStorage.setItem("ntw-tema", novo); } catch (e) { /* sem storage */ }
  });
})();

/* No papel, a descricao do codigo municipal tem de aparecer: num PDF ninguem
   tem onde clicar. Abrir pelo CSS nao funciona - o <details> fechado esconde o
   conteudo por um mecanismo que `display` nao vence de forma confiavel -,
   entao abrimos de verdade antes de imprimir e devolvemos depois. */
(function () {
  var abertos = [];

  function antes() {
    abertos = [];
    var todos = document.querySelectorAll("details:not([open])");
    for (var i = 0; i < todos.length; i++) {
      abertos.push(todos[i]);
      todos[i].open = true;
    }
  }

  function depois() {
    for (var i = 0; i < abertos.length; i++) abertos[i].open = false;
    abertos = [];
  }

  window.addEventListener("beforeprint", antes);
  window.addEventListener("afterprint", depois);
})();
