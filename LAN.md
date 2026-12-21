# WhatsApp MCP sulla rete interna

Questa configurazione systemd è predisposta per Debian, utente admin, directory
`/home/admin/mcp-server/whatsapp-mcp`, IP 192.168.5.100 e rete 192.168.5.0/24.
Riserva questo indirizzo sul router DHCP. Se cambi IP, aggiorna le unità in
`units/`, gli script in `deploy/` e il certificato.

## Collegare il telefono

1. Trasferisci in modo sicuro il certificato pubblico `lan/whatsapp-mcp.crt` sul
   dispositivo client e configurane la fiducia per questo servizio.
2. Apri https://192.168.5.100:18080/login e usa il nome utente `admin`.
   Per leggere la password sul server esegui `cut -d= -f2- lan/login.env`.
3. Dal telefono apri WhatsApp, Dispositivi collegati, Collega un dispositivo
   e scansiona il QR visualizzato sul computer. Il codice si rinnova da solo.
   Chi ha accesso alla pagina può associare un account. Proteggi la password.

La pagina HTTPS consente solo GET su /login e /api/login. Il bridge locale
rimane su http://127.0.0.1:18080/login. Il login remoto usa una password
dedicata, diversa da quella del sistema e dal token MCP.

## Collegare un client MCP

Usa Streamable HTTP su https://192.168.5.100:8765/mcp e autenticazione Bearer.
Recupera il token sul server con `cut -d= -f2- lan/access.env`.
Il token consente anche di leggere e inviare messaggi e ottenere il QR.
Il server MCP locale su http://127.0.0.1:8765/mcp resta senza autenticazione.
La porta 8766 è riservata al servizio locale con autenticazione.
Le reti Docker non fanno parte della LAN autorizzata.

## Installazione e aggiornamento

Servono Go 1.26+, gcc, Python 3.11+, uv, OpenSSL, socat con OpenSSL,
iproute2, systemd e sudo. FFmpeg è facoltativo. Lo ZIP contiene sorgenti e
dipendenze con versioni fissate. La prima compilazione richiede Internet.
Non contiene messaggi, sessioni, chiavi o password. La libreria whatsmeow
aggiornata risolve il rifiuto 405 della versione precedente.

Estrai in /home/admin/mcp-server come admin. Per aggiornare, salva prima
una copia privata della directory esistente e conserva lan/ e whatsapp-bridge/store/.
Esegui dalla directory whatsapp-mcp questi comandi.

```bash
bash deploy/install.sh
whatsapp-mcp-server/.venv/bin/python deploy/check-login.py
systemctl is-active whatsapp-{bridge,mcp,mcp-auth,mcp-lan,login-lan}
```

L'installazione ricompila il bridge, crea i segreti mancanti e riavvia i cinque
servizi. Usa `bash deploy/install.sh --build-only` per compilare senza installare.
Assicurati che le porte previste siano libere prima di una nuova installazione.
Controlla la scadenza con `openssl x509 -in lan/whatsapp-mcp.crt -noout -enddate`.
Per rinnovare il certificato sposta la coppia server.key e whatsapp-mcp.crt
in una directory privata di backup, riesegui l'installazione e aggiorna la
fiducia sui client. Non distribuire server.key, file .env o database.
