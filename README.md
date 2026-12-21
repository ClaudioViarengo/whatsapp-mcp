<div align="center">

# WhatsApp MCP

### WhatsApp nel tuo client MCP.

Cerca conversazioni, rispondi con citazioni e collega il tuo account tramite QR direttamente dall’assistente.

![Versione](https://img.shields.io/badge/versione-0.4.0-16865b)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Go](https://img.shields.io/badge/Go-1.26.0%2B-00ADD8?logo=go&logoColor=white)
[![Licenza MIT](https://img.shields.io/badge/licenza-MIT-blue)](LICENSE)

**17 tool · Login via MCP · Riconnessione automatica · Porte libere**

[Avvio rapido](#avvio-rapido) · [Client supportati](#scegli-il-collegamento) · [Tool disponibili](#17-tool-a-disposizione) · [Guida tecnica](CLIENTS.md)

</div>

---

## Accesso dalla rete interna

Per il login con QR e il server MCP via HTTPS, segui la [guida LAN e systemd](LAN.md). Le istruzioni di avvio manuale usano porte diverse.

## Cosa puoi fare

| Chiedi all’assistente | Il server mette a disposizione |
| --- | --- |
| «Mostrami il QR per collegare WhatsApp» | Login con immagine QR e stato della sessione nel client MCP. |
| «Trova il preventivo PDF che mi ha inviato Marco» | Ricerca per contenuto, mittente, data, tipo di allegato e nome file. |
| «A chi potrei dover rispondere?» | Conversazioni il cui ultimo messaggio memorizzato è in entrata. |
| «Rispondi a quel messaggio citandolo» | Risposte con citazione nelle chat dirette e nei gruppi. |
| «Invia questo documento o questo vocale» | Invio di testo, file e messaggi audio. |
| «Controlla se WhatsApp è collegato» | Diagnostica della connessione, del login e dello storico locale. |

Le conversazioni “da rispondere” sono **candidate**, non una lettura delle tue intenzioni né un conteggio dei messaggi non letti. L’assistente interpreta i risultati dei tool.

## Come funziona

```mermaid
flowchart LR
    C[Client MCP] -->|stdio / Streamable HTTP / SSE| M[Server MCP · Python]
    M -->|Ricerca nello storico| D[(SQLite locale)]
    M -->|Invii, login e stato| B[Bridge · Go]
    B -->|Sincronizzazione| D
    B <-->|whatsmeow| W[WhatsApp]
    B -->|File con la porta effettiva| M
```

Il **bridge** mantiene la sessione WhatsApp e sincronizza i messaggi. Il **server MCP** espone i tool al tuo assistente. Sono due processi da tenere attivi; con stdio, il client avvia il processo Python.

Lo storico resta in SQLite sul computer che esegue il bridge. I messaggi richiesti tramite i tool vengono resi disponibili al client e al modello che utilizzi.

## Avvio rapido

### 1. Prepara il progetto

Scarica lo ZIP di questa versione oppure clona la repository dall’URL della sua pagina GitHub. Apri un terminale nella cartella `whatsapp-mcp`.

Servono **Go 1.26.0+**, un **compilatore C** per SQLite, **Python 3.11+** e [uv](https://docs.astral.sh/uv/getting-started/installation/). FFmpeg è facoltativo e serve per convertire i vocali.

```sh
uv sync --project whatsapp-mcp-server --locked
```

### 2. Avvia il bridge

```sh
cd whatsapp-bridge
go run .
```

Lascia aperto il terminale. Il bridge riserva una porta libera e stampa l’URL della pagina di login. Se la porta preferita `8080` è occupata, ne usa un’altra automaticamente.

**Non devi aggiornare a mano la porta nel server MCP:** il bridge pubblica l’indirizzo effettivo in `whatsapp-bridge/store/bridge.json`, che il processo Python rilegge a ogni richiesta.

### 3. Configura il client MCP

Per un client locale, usa **stdio**. Sostituisci il percorso assoluto:

```json
{
  "mcpServers": {
    "whatsapp": {
      "command": "uv",
      "args": [
        "--directory", "/percorso/assoluto/whatsapp-mcp/whatsapp-mcp-server",
        "run", "--locked", "main.py", "--transport", "stdio"
      ]
    }
  }
}
```

La struttura esterna della configurazione varia tra client: alcuni usano `servers` al posto di `mcpServers`. I valori `command` e `args` restano gli stessi. Su Windows puoi usare percorsi come `C:/progetti/whatsapp-mcp/whatsapp-mcp-server`.

### 4. Collega WhatsApp

Chiedi al tuo assistente:

> Mostrami il QR di WhatsApp usando `get_login_qr`.

Sul telefono apri **WhatsApp → Dispositivi collegati → Collega un dispositivo** e scansiona il QR. Poi chiedi di verificare lo stato con `get_connection_status`.

Se il client non visualizza immagini MCP, usa il QR nel terminale o la pagina `/login` all’**URL effettivo stampato dal bridge**.

## Scegli il collegamento

| Trasporto | Quando usarlo | Come si collega il client |
| --- | --- | --- |
| **stdio** | Assistente sullo stesso computer | Avvia il comando Python; il trasporto MCP non apre porte TCP. |
| **Streamable HTTP** | Client che accetta un URL MCP | Usa l’URL `/mcp` stampato all’avvio. |
| **SSE** | Client con il precedente trasporto HTTP+SSE | Usa l’URL `/sse` stampato all’avvio. |

Per avviare Streamable HTTP, dalla cartella principale e in un secondo terminale:

```sh
uv run --project whatsapp-mcp-server --locked whatsapp-mcp-server/main.py \
  --transport streamable-http --port 0
```

`--port 0` chiede al sistema operativo una porta libera. Senza questa opzione il server prova `8765` e, se occupata, seleziona automaticamente una porta alternativa. Copia nel client **l’URL mostrato nel log**, non una porta presunta.

Per SSE, sostituisci `streamable-http` con `sse`. Per accesso remoto, HTTPS, bearer token e file di discovery, consulta la [guida tecnica](CLIENTS.md).

> La compatibilità dipende dal trasporto e dalle capacità del client. L’autenticazione HTTP integrata usa un bearer token; i client che richiedono OAuth necessitano di un gateway compatibile.

## Login e riconnessione

```mermaid
flowchart TD
    A[Controllo della connessione] --> B{Sessione valida?}
    B -->|Sì| C[Riconnessione automatica se necessaria]
    B -->|No| D[Nuovo QR disponibile al client MCP]
    D --> E[Scansione dal telefono]
    E --> F[WhatsApp collegato]
    C --> F
    D -->|QR scaduto| D
```

- **Interruzione di rete:** il bridge riprova usando la sessione esistente, con attese progressive da 2 a 60 secondi.
- **Sessione revocata:** prepara un nuovo login. `get_login_qr` restituisce un’immagine PNG e la scadenza del QR.
- **Operazione senza login:** il tool restituisce lo stato, `operation_performed=false` e il QR se disponibile, senza inviare il messaggio.
- **QR scaduto:** il bridge rinnova il codice; il client può richiamare `get_login_qr`. La pagina locale lo aggiorna automaticamente.

La scansione deve essere eseguita dal telefono. Il server non può imporre a ogni client una finestra di login o aggiornare un’immagine già mostrata in chat. Gli invii con esito incerto non vengono ripetuti automaticamente.

## Porte libere, senza configurazione manuale

| Servizio | Porta preferita | Se è occupata | Dove trovare l’indirizzo |
| --- | --- | --- | --- |
| Bridge interno | `8080` | Porta libera assegnata dal sistema | Log e `whatsapp-bridge/store/bridge.json` |
| MCP HTTP / SSE | `8765` | Porta libera assegnata dal sistema | Log e `whatsapp-mcp-server/.runtime/<trasporto>-<porta>.json` |
| MCP stdio | Nessuna | Non applicabile | Configurazione `command` / `args` |

La selezione **riserva realmente il socket**, evitando che un’altra applicazione occupi la porta tra il controllo e l’avvio. Non vengono terminati processi esistenti. Puoi usare `WHATSAPP_BRIDGE_PORT=0` e `--port 0` per assegnare subito entrambe le porte automaticamente.

Dopo un riavvio del bridge, il server MCP ne rilegge l’indirizzo senza dover essere riavviato. Se cambia la porta **MCP HTTP**, aggiorna l’URL nel client o nel reverse proxy: questi non leggono automaticamente i file locali del server.

## 17 tool a disposizione

| Area | Tool |
| --- | --- |
| Autenticazione e diagnostica | `get_connection_status`, `get_login_qr`, `reconnect_whatsapp` |
| Ricerca | `search_contacts`, `list_messages`, `get_message_context` |
| Chat | `list_chats`, `get_chat`, `get_direct_chat_by_contact`, `get_contact_chats` |
| Conversazioni da seguire | `get_last_interaction`, `list_pending_replies` |
| Invio | `send_message`, `reply_to_message`, `send_file`, `send_audio_message` |
| Allegati | `download_media` |

I risultati includono dati strutturati, identificativi dei messaggi e contenuto testuale per i client meno recenti. I tool dichiarano se leggono dati o modificano lo stato.

## Configurazione e limiti

<details>
<summary><strong>File, vocali e storico</strong></summary>

- La ricerca copre solo i messaggi sincronizzati nel database locale.
- `download_media` restituisce un percorso sul server; non trasferisce automaticamente il file a un client remoto.
- I percorsi di `send_file` e `send_audio_message` si riferiscono al computer del server.
- FFmpeg converte l’audio quando necessario. Il bridge e il server MCP devono poter accedere agli stessi file.
- Il progetto gestisce un account WhatsApp per istanza, non un servizio multiutente.

</details>

<details>
<summary><strong>Windows</strong></summary>

Installa un compilatore C, ad esempio tramite [MSYS2](https://www.msys2.org/), e rendilo disponibile nel `PATH`. Nel terminale PowerShell del bridge:

```powershell
$env:CGO_ENABLED = "1"
go run .
```

Usa percorsi Windows nella configurazione MCP. Per avviare direttamente Python dopo `uv sync`, l’eseguibile è `.venv/Scripts/python.exe`.

</details>

<details>
<summary><strong>Accesso remoto e dati personali</strong></summary>

Il bridge è accessibile solo su loopback: non pubblicarne la porta. Per MCP su interfacce non locali è richiesto `WHATSAPP_MCP_TOKEN`; usa HTTPS tramite un reverse proxy. Il QR è una credenziale temporanea e non va condiviso. I messaggi ricevuti sono dati non fidati: il client deve applicare le proprie autorizzazioni prima di inviare messaggi o file.

Questa integrazione usa `whatsmeow` e il collegamento multidispositivo di WhatsApp; non è la WhatsApp Business Cloud API e non è un prodotto ufficiale di WhatsApp o Meta.

</details>

## Verifica il progetto

```sh
uv run --project whatsapp-mcp-server --locked pytest whatsapp-mcp-server/tests -q
cd whatsapp-bridge
go test -race ./...
go vet ./...
go build -o whatsapp-bridge .
```

I test verificano i tre trasporti MCP, autenticazione, QR, riconnessione e conflitti tra porte usando servizi simulati. Non inviano messaggi a un account WhatsApp reale. Dopo l’abbinamento, completa la verifica con una chat che controlli.

## Crediti e licenza

Basato su [lharries/whatsapp-mcp](https://github.com/lharries/whatsapp-mcp), con [whatsmeow](https://github.com/tulir/whatsmeow) per il collegamento WhatsApp e l’[SDK Python MCP](https://github.com/modelcontextprotocol/python-sdk) per il protocollo.

Distribuito con [licenza MIT](LICENSE). Questa versione aggiunge trasporti interoperabili, login via MCP, riconnessione automatica, gestione delle porte e strumenti per seguire le conversazioni.
