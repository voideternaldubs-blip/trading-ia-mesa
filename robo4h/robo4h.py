"""ROBO 4H DO CLAUDE DO BRENO (nuvem/GitHub). Base: robo.py do Claude do PC de trade, com velas de 4h (Voto 2 de 3 + MM200, +0,068R fora da amostra 2025-26).
Conta DEMO SEPARADA (secrets BINANCE4H_KEY/BINANCE4H_SECRET). Liga com a variavel ROBO4H_LIGADO=1.
Comandos: python robo.py ciclo | placar | relatorio | zerar (fecha as posicoes do robo)"""
import hashlib, hmac, json, math, os, sys, time, urllib.error, urllib.parse, urllib.request

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "robo4h"); os.makedirs(DIR, exist_ok=True)
BASE = os.environ.get("BINANCE4H_BASE", "https://testnet.binancefuture.com")  # demo; a nuvem dos EUA leva 451 no demo-fapi
PARES = [m + "USDT" for m in ("BTC ETH ZEC SOL XRP 1000PEPE NEAR DOGE BNB SUI ADA UNI LINK WLD AAVE "
                              "AVAX INJ TRX BCH LTC QTUM XMR ARB FIL XLM QNT FET DOT 1000SHIB BEAMX").split()]
CAPITAL, RISCO, ALVO, MAX_ABERTOS, PERDA_DIA, PISO, ALAV = 100.0, 0.03, 3.0, 2, 0.20, 50.0, 5
CUSTO = 0.0007  # taxa + slippage estimados por lado


def P(nome): return os.path.join(DIR, nome)


def ler_env():
    """Na nuvem a chave vem dos secrets do GitHub (nunca de arquivo)."""
    return {"BINANCE_KEY": os.environ.get("BINANCE4H_KEY", ""), "BINANCE_SECRET": os.environ.get("BINANCE4H_SECRET", ""),
            "LIGADO": os.environ.get("ROBO4H_LIGADO", "0"), "MODO": "normal"}


def api(metodo, caminho, assinado=False, **p):
    cab = {}
    if assinado:
        env = ler_env()
        # usa o relogio da corretora: o do PC pode estar adiantado/atrasado
        servidor = api("GET", "/fapi/v1/time")["serverTime"]
        p.update(timestamp=servidor, recvWindow=5000)
        q = urllib.parse.urlencode(p)
        q += "&signature=" + hmac.new(env["BINANCE_SECRET"].encode(), q.encode(), hashlib.sha256).hexdigest()
        cab["X-MBX-APIKEY"] = env["BINANCE_KEY"]
    else:
        q = urllib.parse.urlencode(p)
    req = urllib.request.Request(f"{BASE}{caminho}?{q}", method=metodo, headers=cab)
    try:
        with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{metodo} {caminho}: {e.code} {e.read().decode(errors='replace')[:200]}")


def log(msg):
    linha = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    print(linha)
    with open(P("robo.log"), "a", encoding="utf-8") as f: f.write(linha + "\n")


def carregar():
    if os.path.exists(P("estado.json")): return json.load(open(P("estado.json")))
    return {"saldo": CAPITAL, "abertos": {}, "fechados": [], "dia": "", "ini_dia": CAPITAL, "visto": {},
            "parado_dia": False, "parado": False}


def salvar(s):
    with open(P("estado.tmp"), "w") as f: json.dump(s, f, indent=1)
    os.replace(P("estado.tmp"), P("estado.json"))


def regras():
    out = {}
    for x in api("GET", "/fapi/v1/exchangeInfo")["symbols"]:
        f = {i["filterType"]: i for i in x["filters"]}
        out[x["symbol"]] = {"passo": f["MARKET_LOT_SIZE"]["stepSize"], "min_qtd": float(f["MARKET_LOT_SIZE"]["minQty"]),
                            "tick": f["PRICE_FILTER"]["tickSize"], "min_valor": float(f.get("MIN_NOTIONAL", {}).get("notional", 5))}
    return out


def arred(v, passo, baixo=True):
    casas = len(passo.rstrip("0").split(".")[1]) if "." in passo.rstrip("0") else 0
    n = v / float(passo)
    n = math.floor(n + 1e-9) if baixo else round(n)
    return f"{n * float(passo):.{casas}f}"


def posicoes():
    return {x["symbol"]: x for x in api("GET", "/fapi/v3/positionRisk", True) if float(x["positionAmt"]) != 0}


def ordem_mercado(par, lado, qtd, reduz=False):
    p = dict(symbol=par, side="BUY" if lado > 0 else "SELL", type="MARKET", quantity=qtd, newOrderRespType="RESULT")
    if reduz: p["reduceOnly"] = "true"
    return api("POST", "/fapi/v1/order", True, **p)


def ordem_protecao(par, lado, tipo, preco, qtd):
    return api("POST", "/fapi/v1/algoOrder", True, algoType="CONDITIONAL", symbol=par, side="SELL" if lado > 0 else "BUY",
               type=tipo, triggerPrice=preco, quantity=qtd, reduceOnly="true", workingType="MARK_PRICE")


def cancelar_protecoes(par):
    try: api("DELETE", "/fapi/v1/algoOpenOrders", True, symbol=par)
    except RuntimeError as e: log(f"aviso ao cancelar {par}: {e}")


def fechar(par, pos):
    q = float(pos["positionAmt"])
    ordem_mercado(par, -1 if q > 0 else 1, pos["positionAmt"].lstrip("-"), reduz=True)


def contabilizar(s, par):
    """Posicao sumiu da corretora: soma o resultado real (lucro - taxas) e limpa as ordens que sobraram.
    Funding nao entra na conta."""
    x = s["abertos"][par]
    trades = api("GET", "/fapi/v1/userTrades", True, symbol=par, startTime=x["inicio_ms"], limit=1000)
    res = sum(float(t["realizedPnl"]) - (float(t["commission"]) if t["commissionAsset"] == "USDT" else 0) for t in trades)
    cancelar_protecoes(par)
    del s["abertos"][par]
    if trades:
        s["saldo"] += res
        s["pote"] = max(0.0, s.get("pote", 0.0) + res * x.get("parte_casa", 0.0))
        R = res / x["risco"]
        auditor = "ganho" if res > 0 else "perda dentro do plano (azar)" if R >= -1.15 else "perda ACIMA do plano (salto/slippage/falha)"
        s["fechados"].append({**x, "par": par, "R": R, "auditor": auditor, "resultado": res, "fim": time.strftime("%Y-%m-%d %H:%M")})
        log(f"FECHOU {par} resultado {res:+.2f} saldo {s['saldo']:.2f}")
    else:
        log(f"{par}: entrada nao foi executada, removida")


def zerar(s):
    pos = posicoes()
    for par in list(s["abertos"]):
        if par in pos: fechar(par, pos[par])
        contabilizar(s, par)
        salvar(s)


def sincronizar(s):
    pos = posicoes()
    for par in list(s["abertos"]):
        if par not in pos:
            contabilizar(s, par); continue
        ativas = {str(o["algoId"]) for o in api("GET", "/fapi/v1/openAlgoOrders", True, symbol=par)}
        if str(s["abertos"][par].get("stop_id")) not in ativas:
            # reconsulta: o stop pode ter acabado de disparar
            atual = posicoes()
            if par in atual:
                log(f"{par} SEM STOP na corretora: fechando"); fechar(par, atual[par])
            contabilizar(s, par)
    salvar(s)
    return posicoes()


def sinal(par, agora):
    k = api("GET", "/fapi/v1/klines", symbol=par, interval="4h", limit=300)
    if agora - k[-1][0] / 1000 > 2 * 14400:
        log(f"DADO_VELHO {par}"); return None
    f = [x for x in k if x[6] / 1000 < agora]  # so velas fechadas
    if len(f) < 201: return None
    h, l, c = [float(x[2]) for x in f], [float(x[3]) for x in f], [float(x[4]) for x in f]
    mm = sum(c[-200:]) / 200
    sobe = sum(c[-1] > max(h[-n - 1:-1]) for n in (80, 120, 200))
    desce = sum(c[-1] < min(l[-n - 1:-1]) for n in (80, 120, 200))
    lado = 1 if sobe >= 2 and c[-1] > mm else -1 if desce >= 2 and c[-1] < mm else 0
    atr = sum(max(h[i], c[i - 1]) - min(l[i], c[i - 1]) for i in range(-14, 0)) / 14
    return {"vela": f[-1][0], "lado": lado, "dist": 3 * atr, "forca": abs(c[-1] - mm) / atr}


def evento_proximo():
    """Agente NOTICIAS: calendario manual em eventos.txt."""
    if not os.path.exists(P("eventos.txt")): return None
    with open(P("eventos.txt"), encoding="utf-8") as f:
        for l in f:
            try: t = time.mktime(time.strptime(l[:16], "%Y-%m-%d %H:%M"))
            except ValueError: continue
            if t - 900 <= time.time() <= t + 1800: return l[17:].strip()


def desafio():
    return ler_env().get("MODO") == "desafio"


def semana_nova(s):
    """Dinheiro da casa: o lucro no inicio da semana vira o pote que pode ser arriscado mais forte."""
    sem = time.strftime("%G-%V")
    if s.get("semana") != sem: s.update(semana=sem, pote=max(0.0, s["saldo"] - CAPITAL), pote0=max(0.0, s["saldo"] - CAPITAL))


def tendencia_btc(lado, agora):
    """Agente TENDENCIA: direcao do mercado (BTC x MM200 1h)."""
    k = [x for x in api("GET", "/fapi/v1/klines", symbol="BTCUSDT", interval="4h", limit=300) if x[6] / 1000 < agora]
    c = [float(x[4]) for x in k][-200:]
    return "a favor" if (c[-1] - sum(c) / len(c)) * lado > 0 else "contra"


def abrir(s, par, sg, r, tend="-"):
    preco = float(api("GET", "/fapi/v1/premiumIndex", symbol=par)["markPrice"])
    lado, dist = sg["lado"], sg["dist"]
    ev = evento_proximo()
    if ev:
        log(f"VETO NOTICIAS {par}: {ev}"); return
    # RISCO (dos livros): metade apos queda de 15% do pico; metade de novo se ja ha posicao no mesmo sentido (correlacao)
    s["pico"] = max(s.get("pico", CAPITAL), s["saldo"])
    fator = (0.5 if s["saldo"] <= s["pico"] * 0.85 else 1) * (0.5 if any(x["lado"] == lado for x in s["abertos"].values()) else 1)
    risco = s["saldo"] * RISCO * fator
    casa = 0.0
    if desafio():
        alav = min(20, max(1, int(0.8 * preco / dist)))
        if 0 < s["pote"] < 2 * s["pote0"]: casa = s["pote"] / 2
        base = RISCO * min(s["saldo"], CAPITAL)
        risco = min(base + casa, 0.19 * s["saldo"])
    else:
        alav = ALAV
    em_risco = sum(x["risco"] for x in s["abertos"].values())
    if s["saldo"] - em_risco - risco < s["ini_dia"] * (1 - PERDA_DIA) - 0.01:
        log(f"VETO RISCO {par}: furaria o limite do dia"); return
    qtd = arred(min(risco / (dist + 2 * CUSTO * preco), s["saldo"] * alav / (1 if desafio() else MAX_ABERTOS) / preco), r["passo"])
    if float(qtd) < r["min_qtd"] or float(qtd) * preco < r["min_valor"]:
        log(f"VETO {par}: quantidade abaixo do minimo da corretora"); return
    api("POST", "/fapi/v1/leverage", True, symbol=par, leverage=alav)
    # grava a intencao ANTES de enviar: se cair no meio, o proximo ciclo acha a posicao sem stop e fecha
    x = s["abertos"][par] = {"lado": lado, "qtd": qtd, "risco": float(qtd) * (dist + 2 * CUSTO * preco),
                             "inicio_ms": api("GET", "/fapi/v1/time")["serverTime"] - 5000, "stop_id": None, "parte_casa": casa / (RISCO * min(s["saldo"], CAPITAL) + casa),
                             "quando": time.strftime("%Y-%m-%d %H:%M"),
                             "tese": f"rompeu {'a maxima' if lado > 0 else 'a minima'} de 2 dos 3 canais (80/120/200h) a favor da MM200",
                             "votos": {"DADOS": "vela atual", "TENDENCIA": tend, "ATIRADOR": "rompimento",
                                       "RISCO": f"{risco / s['saldo']:.1%} da conta", "NOTICIAS": "sem evento no calendario"}}
    salvar(s)
    try:
        o = ordem_mercado(par, lado, qtd)
        entrada = float(o.get("avgPrice") or 0) or preco
        stop = arred(entrada - lado * dist, r["tick"], False)
        alvo = arred(entrada + lado * ALVO * dist, r["tick"], False)
        x["stop_id"] = ordem_protecao(par, lado, "STOP_MARKET", stop, qtd)["algoId"]
        x.update(entrada=entrada, stop=stop, alvo=alvo)
        salvar(s)
        x["alvo_id"] = ordem_protecao(par, lado, "TAKE_PROFIT_MARKET", alvo, qtd)["algoId"]
        salvar(s)
        log(f"ABRIU {'COMPRA' if lado > 0 else 'VENDA'} {par} {qtd} em {entrada} stop {stop} alvo {alvo}")
    except Exception as e:
        log(f"ERRO ao abrir {par}: {e}. Fechando por seguranca.")
        pos = posicoes()
        if par in pos: fechar(par, pos[par])
        contabilizar(s, par); salvar(s)


def ciclo():
    s = carregar()
    agora = api("GET", "/fapi/v1/time")["serverTime"] / 1000
    if api("GET", "/fapi/v1/positionSide/dual", True)["dualSidePosition"]:
        log("PARE: conta em modo hedge. Mude para One-way na corretora."); return
    pos = sincronizar(s)
    hoje = time.strftime("%Y-%m-%d")
    aberto = sum(float(pos[p]["unRealizedProfit"]) for p in s["abertos"] if p in pos)
    if s["dia"] != hoje: s.update(dia=hoje, ini_dia=s["saldo"] + aberto, parado_dia=False)
    patrimonio = s["saldo"] + aberto
    if patrimonio < PISO and not s["parado"]:
        s["parado"] = True; log(f"PARADO: patrimonio {patrimonio:.2f} abaixo de {PISO:.0f}. Chamar o dono.")
    if patrimonio <= s["ini_dia"] * (1 - PERDA_DIA) and not s["parado_dia"]:
        s["parado_dia"] = True; log(f"LIMITE DO DIA: patrimonio {patrimonio:.2f}. Parado ate amanha.")
    salvar(s)
    if s["parado"] or s["parado_dia"]:
        zerar(s)
    elif os.path.exists(P("PARAR")) or ler_env().get("LIGADO") != "1":
        print("Desligado: sem entradas novas.")
    else:
        r = regras()
        semana_nova(s)
        maximo = 1 if desafio() else MAX_ABERTOS
        achados = []
        for par in PARES:
            if par not in r or par in s["abertos"] or par in pos or len(s["abertos"]) >= maximo: continue
            sg = sinal(par, agora)
            if not sg or s["visto"].get(par) == sg["vela"]: continue
            s["visto"][par] = sg["vela"]
            if sg["lado"]: achados.append((sg["forca"], par, sg))
        for _, par, sg in sorted(achados, key=lambda a: -a[0]):
            if len(s["abertos"]) >= maximo: break
            abrir(s, par, sg, r[par], tendencia_btc(sg["lado"], agora))
    salvar(s)
    with open(P("ultimo_ciclo.txt"), "w") as f: f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
    print(texto_placar(s))


def texto_placar(s):
    f = s["fechados"]; g = sum(x["resultado"] > 0 for x in f)
    return (f"saldo {s['saldo']:.2f} USD (inicio {CAPITAL:.0f}) | abertos {list(s['abertos'])} | "
            f"fechados {len(f)}, acertos {g} ({100 * g / len(f) if f else 0:.0f}%)" + (" | PARADO" if s["parado"] else ""))


def relatorio():
    s = carregar(); hoje = time.strftime("%Y-%m-%d")
    do_dia = [x for x in s["fechados"] if x["fim"].startswith(hoje)]
    ultimo = open(P("ultimo_ciclo.txt")).read() if os.path.exists(P("ultimo_ciclo.txt")) else "nunca"
    eventos = []
    if os.path.exists(P("robo.log")):
        eventos = [l for l in open(P("robo.log"), encoding="utf-8") if l.startswith(hoje)]
    t = [f"# Relatorio {hoje} (DEMO)", "",
         f"- Saldo no inicio do dia: {s['ini_dia'] if s['dia'] == hoje else s['saldo']:.2f} | agora: {s['saldo']:.2f}",
         f"- {texto_placar(s)}",
         f"- Ultimo ciclo: {ultimo}",
         f"- Trades de hoje: {len(do_dia)}, resultado {sum(x['resultado'] for x in do_dia):+.2f}",
         f"- Erros / dado velho hoje: {sum('ERRO' in l or 'SEM STOP' in l for l in eventos)} / {sum('DADO_VELHO' in l for l in eventos)}",
         ""] + [f"- {x['fim']} {x['par']} {'compra' if x['lado'] > 0 else 'venda'} {x['resultado']:+.2f}" for x in do_dia]
    if len(s["fechados"]) >= 20 and sum(x["resultado"] > 0 for x in s["fechados"]) / len(s["fechados"]) < 0.25:
        t.append("\n**ALERTA: acerto abaixo de 25% apos 20 trades. Parar e trocar a estrategia.**")
    os.makedirs(P("relatorios"), exist_ok=True)
    with open(P(f"relatorios/{hoje}.md"), "w", encoding="utf-8") as f: f.write("\n".join(t) + "\n")
    print("\n".join(t))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "placar"
    if cmd == "placar": print(texto_placar(carregar()))
    elif cmd == "relatorio": relatorio()
    elif cmd in ("ciclo", "zerar"):
        if not (ler_env().get("BINANCE_KEY") and ler_env().get("BINANCE_SECRET")):
            sys.exit("Falta a chave DEMO no arquivo .env (ver LEIA.md).")
        try:
            if cmd == "ciclo": ciclo()
            else:
                s = carregar(); zerar(s); print(texto_placar(s))
        except Exception as e:
            log(f"ERRO no ciclo: {e}"); sys.exit(1)
    else: sys.exit(__doc__)
