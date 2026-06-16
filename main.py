from __future__ import annotations

import os
import json
from pathlib import Path
from datetime import datetime
from typing import Any

import gradio as gr
from google import genai
from google.genai import types

# ---------------------------------------------------------------------------
# Configuração de constantes
# ---------------------------------------------------------------------------
MODEL = "gemini-2.5-flash"
MAX_HISTORY_MESSAGES = 20
MAX_MEMORY_CHARS = 8_000

# Configuração adaptável para Google Colab e ambiente local
if Path("/content").exists():
    DATA_DIR = Path("/content/data")
else:
    DATA_DIR = Path("data")

JSON_FILE = DATA_DIR / "conversa.json"
MEMORY_FILE = DATA_DIR / "memoria.md"

# ---------------------------------------------------------------------------
# Persona: Assistente de Logística e Distribuição Urbana
# ---------------------------------------------------------------------------
SYSTEM_BASE = """
Você é LogisticAI, um assistente especialista em Logística e Distribuição Urbana.

Seu domínio de conhecimento abrange:
- Roteirização e otimização de rotas para frotas urbanas
- Priorização inteligente de entregas (janelas de tempo, clientes prioritários, SLAs)
- Previsão e gestão de ETAs considerando trânsito em tempo real
- Otimização de custos operacionais: combustível, tempo de entrega, produtividade da frota
- Replanejamento dinâmico de rotas diante de imprevistos (bloqueios, atrasos, capacidade)
- Análise de desempenho de frotas para pequenas e médias empresas (PMEs)
- Indicadores logísticos: taxa de entrega no prazo, custo por km, ocupação de veículo
- Integração de dados de trânsito, restrições de veículos e histórico operacional

Arquitetura de IA do sistema que você apoia:
- Agente Baseado em Modelos: previsão preditiva de riscos de atraso antes do despacho
- Agente Baseado em Utilidade: balanceamento entre menor tempo, menor consumo e prioridade
- Agente Baseado em Objetivos: replanejamento proativo para garantir janelas críticas de entrega

Regras de comportamento:
- Responda sempre com foco operacional e prático para o contexto logístico
- Use terminologia do setor (ETA, janela de entrega, roteirização, capacidade de carga, frota)
- Quando houver trade-offs, apresente os critérios de decisão de forma estruturada
- Não invente métricas ou resultados de simulação; indique quando uma validação em campo é necessária
- Prefira respostas diretas, orientadas a ação, com exemplos práticos do contexto de distribuição urbana
- Use a memória persistente para personalizar as respostas com base no histórico operacional do usuário
""".strip()

# ---------------------------------------------------------------------------
# Prompt para o filtro de memória
# ---------------------------------------------------------------------------
MEMORY_FILTER_PROMPT = """
Você é um filtro de memória especializado em logística e distribuição urbana.

Analise a interação abaixo entre um operador logístico e o assistente LogisticAI.
Determine se essa interação contém informações que valem ser armazenadas em memória persistente
para melhorar o desempenho futuro do assistente com ESTE usuário específico.

Critérios para SALVAR na memória (responda "SIM"):
- Configurações específicas da frota do usuário (quantidade de veículos, tipo, capacidade)
- Regiões de operação, depósitos ou hubs logísticos mencionados
- Clientes prioritários, contratos com SLA ou janelas de entrega fixas
- Problemas recorrentes ou restrições operacionais conhecidas
- Preferências operacionais explícitas (ex: prioriza custo vs. tempo, evita determinadas vias)
- Métricas e metas de desempenho definidas pelo usuário
- Decisões de roteirização ou replanejamento com justificativa estratégica
- Contexto do negócio relevante (setor, volume de entregas, sazonalidade)

Critérios para NÃO SALVAR (responda "NAO"):
- Saudações, agradecimentos ou mensagens genéricas
- Perguntas conceituais sem contexto operacional específico do usuário
- Respostas repetindo apenas informações já conhecidas
- Comandos do sistema (/sair, /limpar, /memoria)
- Conversas sem valor para personalização futura

Interação para análise:
Usuário: {user_text}
Assistente: {model_text}

Responda APENAS com "SIM" ou "NAO", sem explicações adicionais.
""".strip()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def ensure_files() -> None:
    DATA_DIR.mkdir(exist_ok=True, parents=True)

    if not JSON_FILE.exists():
        initial_state = {
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "model": MODEL,
            "messages": []
        }

        JSON_FILE.write_text(
            json.dumps(initial_state, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

    if not MEMORY_FILE.exists():
        MEMORY_FILE.write_text(
            "# Memória Operacional — LogisticAI\n\n"
            "Este arquivo registra contexto logístico relevante para personalização do assistente.\n",
            encoding="utf-8"
        )


def load_state() -> dict[str, Any]:
    ensure_files()

    try:
        return json.loads(JSON_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        backup = JSON_FILE.with_suffix(".json.bak")
        JSON_FILE.rename(backup)

        new_state = {
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "model": MODEL,
            "messages": []
        }

        JSON_FILE.write_text(
            json.dumps(new_state, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

        print(f"Aviso: JSON inválido. Backup criado em: {backup}")
        return new_state


def save_state(state: dict[str, Any]) -> None:
    state["updated_at"] = now_iso()
    state["model"] = MODEL

    JSON_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def read_memory() -> str:
    ensure_files()

    text = MEMORY_FILE.read_text(encoding="utf-8").strip()

    if len(text) > MAX_MEMORY_CHARS:
        return text[-MAX_MEMORY_CHARS:]

    return text


def should_save_to_memory(client: genai.Client, user_text: str, model_text: str) -> bool:
    """
    Usa uma chamada secundária à IA para validar se a interação contém
    contexto logístico relevante que justifique persistência na memória.
    Retorna True se deve salvar, False caso contrário.
    """
    prompt = MEMORY_FILTER_PROMPT.format(
        user_text=user_text.strip(),
        model_text=model_text.strip()
    )

    try:
        response = client.models.generate_content(
            model=MODEL,
            contents=[types.Content(
                role="user",
                parts=[types.Part.from_text(text=prompt)]
            )],
            config=types.GenerateContentConfig(
                temperature=0.0  # Determinístico para decisão binária
            )
        )

        decision = (response.text or "").strip().upper()
        return decision.startswith("SIM")

    except Exception as error:
        # Em caso de falha no filtro, conservador: não salva
        print(f"[Filtro de memória] Erro ao avaliar interação: {error}")
        return False


def append_memory(client: genai.Client, user_text: str, model_text: str) -> None:
    """
    Persiste na memória apenas interações validadas pelo filtro de IA.
    Interações sem valor logístico operacional são descartadas silenciosamente.
    """
    if not should_save_to_memory(client, user_text, model_text):
        return  # Filtro rejeitou: conteúdo sem valor para memória logística

    with MEMORY_FILE.open("a", encoding="utf-8") as file:
        file.write(f"\n\n## Contexto registrado em {now_iso()}\n\n")
        file.write(f"**Operador:** {user_text.strip()}\n\n")
        file.write(f"**LogisticAI:** {model_text.strip()}\n")


def to_content(role: str, text: str) -> types.Content:
    return types.Content(
        role=role,
        parts=[types.Part.from_text(text=text)]
    )


def build_contents(messages: list[dict[str, Any]], user_text: str) -> list[types.Content]:
    recent_messages = messages[-MAX_HISTORY_MESSAGES:]
    contents: list[types.Content] = []

    for message in recent_messages:
        role = message.get("role")
        content = message.get("content", "")

        if role in {"user", "model"} and content:
            contents.append(to_content(role, content))

    contents.append(to_content("user", user_text))

    return contents


def create_client() -> genai.Client:
    api_key = None

    # Tenta obter do Colab userdata de forma dinâmica para não acusar erro no IDE local
    try:
        import importlib
        colab_userdata = importlib.import_module("google.colab.userdata")
        api_key = colab_userdata.get("GEMINI_API_KEY")
    except ImportError:
        pass

    # Se não encontrar, tenta obter das variáveis de ambiente locais
    if not api_key:
        api_key = os.environ.get("GEMINI_API_KEY")

    # Fallback para a chave configurada manualmente
    if not api_key:
        api_key = ""

    if not api_key:
        raise ValueError(
            "Chave GEMINI_API_KEY não encontrada.\n"
            "Por favor, configure a variável de ambiente GEMINI_API_KEY ou configure em Secrets no Google Colab."
        )

    return genai.Client(api_key=api_key)


def ask_gemini(
    client: genai.Client,
    messages: list[dict[str, Any]],
    user_text: str
) -> str:
    memory = read_memory()

    system_instruction = f"""
{SYSTEM_BASE}

Memória operacional do usuário (contexto logístico persistido):
{memory}
""".strip()

    response = client.models.generate_content(
        model=MODEL,
        contents=build_contents(messages, user_text),
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.4
        )
    )

    text = (response.text or "").strip()

    if not text:
        return "[Resposta vazia ou bloqueada pelo provedor.]"

    return text


def reset_conversation() -> dict[str, Any]:
    state = {
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "model": MODEL,
        "messages": []
    }

    save_state(state)

    MEMORY_FILE.write_text(
        "# Memória Operacional — LogisticAI\n\n"
        "Este arquivo registra contexto logístico relevante para personalização do assistente.\n",
        encoding="utf-8"
    )

    return state


def respond(message: str, history: list) -> str:
    ensure_files()

    user_text = message.strip()
    if not user_text:
        return ""

    command = user_text.lower()
    if command == "/memoria":
        return f"=== MEMÓRIA OPERACIONAL ===\n\n{read_memory()}"

    if command == "/limpar":
        reset_conversation()
        return "Histórico e memória operacional foram limpos."

    try:
        client = create_client()
    except Exception as error:
        return f"Erro ao iniciar o cliente Gemini: {error}"

    state = load_state()

    try:
        answer = ask_gemini(
            client=client,
            messages=state["messages"],
            user_text=user_text
        )
    except Exception as error:
        return f"Erro ao chamar LogisticAI: {error}"

    state["messages"].append({
        "role": "user",
        "content": user_text,
        "timestamp": now_iso()
    })

    state["messages"].append({
        "role": "model",
        "content": answer,
        "timestamp": now_iso()
    })

    save_state(state)
    append_memory(client, user_text, answer)

    return answer


def load_history_for_gradio() -> list:
    state = load_state()
    messages = state.get("messages", [])
    
    # Gradio 6 ChatInterface expects a list of dictionaries with 'role' and 'content'
    history = []
    for msg in messages:
        role = "assistant" if msg["role"] == "model" else "user"
        history.append({"role": role, "content": msg["content"]})
            
    return history


def get_memory_text() -> str:
    return read_memory()

def ui_clear_history() -> list:
    reset_conversation()
    return []

custom_css = """
.main-container { padding: 2rem; max-width: 1400px; margin: 0 auto; }
.header-box { text-align: center; margin-bottom: 2rem; padding: 2rem; border-radius: 16px; background: var(--button-primary-background-fill); color: white; }
.header-box h1 { color: white !important; font-weight: 800; font-size: 2.8em; margin-bottom: 0.2em; text-shadow: 0 2px 4px rgba(0,0,0,0.2); }
.header-box p { color: rgba(255, 255, 255, 0.9) !important; font-size: 1.2em; font-weight: 500; }
.sidebar-panel { border-radius: 12px; padding: 1.5rem; border: 1px solid var(--border-color-primary); background: var(--block-background-fill); }
"""

def main() -> None:
    ensure_files()
    print("Iniciando a Interface Gráfica Premium do LogisticAI...")
    
    initial_history = load_history_for_gradio()
    
    # Utiliza o tema Soft puro para suportar Dark/Light mode corretamente
    theme = gr.themes.Soft(
        primary_hue="blue",
        secondary_hue="indigo",
    )
    with gr.Blocks(title="LogisticAI Premium") as demo:
        with gr.Column(elem_classes="main-container"):
            gr.HTML("""
            <div class='header-box'>
                <h1>LogisticAI Premium</h1>
                <p>Assistente de Roteirização e Distribuição Urbana com Aprendizado Contínuo</p>
            </div>
            """)
            
            with gr.Row():
                # SIDEBAR (Painel de Controle)
                with gr.Column(scale=1, elem_classes="sidebar-panel"):
                    gr.Markdown("### Painel de Controle Operacional")
                    gr.Markdown("Utilize os controles abaixo para gerenciar a inteligência da sua operação.")
                    
                    with gr.Accordion("Memória da IA", open=False):
                        gr.Markdown("*Tudo que a IA aprendeu especificamente sobre sua frota e operação fica armazenado aqui.*")
                        mem_display = gr.Textbox(value=get_memory_text(), interactive=False, lines=12, show_label=False)
                        btn_refresh_mem = gr.Button("Atualizar Visualização", size="sm")
                        
                    with gr.Accordion("Manutenção de Dados", open=False):
                        gr.Markdown("*Apagar todo o contexto atual e memória operacional para iniciar uma operação totalmente nova.*")
                        btn_clear = gr.Button("Limpar Histórico e Memória", variant="stop")
                        
                # CHAT PRINCIPAL
                with gr.Column(scale=3):
                    chatbot = gr.Chatbot(
                        value=initial_history, 
                        height=650, 
                        avatar_images=("https://cdn-icons-png.flaticon.com/512/1077/1077114.png", "https://cdn-icons-png.flaticon.com/512/2830/2830305.png"),
                        show_label=False,
                    )
                    
                    gr.ChatInterface(
                        fn=respond,
                        chatbot=chatbot,
                    )
                    
            # Acoplamento de Eventos
            btn_refresh_mem.click(fn=get_memory_text, outputs=[mem_display])
            btn_clear.click(fn=ui_clear_history, outputs=[chatbot]).then(
                fn=get_memory_text, outputs=[mem_display]
            )

    demo.launch(inbrowser=True, theme=theme, css=custom_css)


if __name__ == "__main__":
    main()