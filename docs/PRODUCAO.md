# Publicar o Achadinhos para um cliente

## O que fica separado

Cada cliente tem uma cópia do Hub com domínio exclusivo, chave de sessão, banco PostgreSQL 17, usuário de banco, redes, volumes, motor e credenciais de integração próprios. Cada usuário com permissão de operador dentro dessa instalação pode gerenciar as ofertas do mesmo cliente. Para atender a um segundo afiliado independente, gere outra instalação, com outro identificador, outra porta e outro domínio. Uma conta de operador adicional no mesmo banco compartilha a fila.

O acesso administrativo à VPS ou ao Docker dá acesso aos dados dos clientes nessa VPS. Reserve-o à equipe de infraestrutura. A [separação de projetos do Compose](https://docs.docker.com/compose/how-tos/project-name/) permite executar as instalações no mesmo host.

## Primeira implantação

Use uma VPS Linux com Docker Engine, Compose v2 recente, Python 3 e Caddy instalado no host. Aponte o DNS do cliente para a VPS. Reserve as portas públicas 80 e 443 para o proxy. Mantenha o banco e os processos internos sem portas públicas. O exemplo usa o identificador `loja01`, o domínio `ofertas.exemplo.com.br` e a porta privada `18001`. Substitua os três valores.

Copie o projeto para a VPS com os arquivos das etapas anteriores e as migrações até 0023. Não copie o `.env` de desenvolvimento, a sessão do WhatsApp, o SQLite ou a pasta `.venv` para o servidor. O procedimento cria um banco novo. A transferência de dados de uma operação existente exige uma migração de dados planejada e conferida em separado.

```sh
python3 deploy/cliente.py loja01 ofertas.exemplo.com.br 18001
sh deploy/hub.sh loja01 config --quiet
sh deploy/hub.sh loja01 up -d --build
sh deploy/hub.sh loja01 ps -a
```

O gerador escreve `clientes/loja01.env` e `clientes/loja01.caddy`. Ele recusa sobrescrever arquivos. Mantenha a configuração privada e uma cópia criptografada fora do host. O comando `config` sem `--quiet` pode exibir segredos. As senhas do PostgreSQL são aplicadas ao criar o volume. Para rotacioná-las em um banco existente, altere também os papéis no banco.

O script `deploy/hub.sh` seleciona o projeto e o arquivo do cliente. Use-o em todos os comandos no servidor para evitar misturar credenciais com as do terminal. O serviço `preparar` deve encerrar com código zero. Ele aplica as migrações, registra a identidade do cliente e pausa o motor no primeiro início. O [Compose controla a ordem de inicialização](https://docs.docker.com/compose/how-tos/startup-order/) pelo estado do banco e pela conclusão desse serviço.

## HTTPS e acesso

Instale o arquivo de site gerado no diretório de sites do Caddy. Inclua uma única vez a linha `import /etc/caddy/sites/*.caddy` no Caddyfile do host, fora dos blocos de site. Preserve os demais sites. Em uma VPS administrada com systemd, use uma conta com permissão para executar os comandos a seguir.

```sh
sudo install -d /etc/caddy/sites
sudo install -m 644 clientes/loja01.caddy /etc/caddy/sites/loja01.caddy
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
curl -fsS -o /dev/null -w '%{http_code}\n' https://ofertas.exemplo.com.br/saude/
sh deploy/hub.sh loja01 exec web python manage.py criar_operador afiliado
```

O endereço de saúde deve retornar 204. O operador entra por `/hub/entrar/`. O comando solicita a senha duas vezes no terminal, aplica os validadores do Django e concede somente a permissão `catalogo.operar_hub`. Para um administrador técnico separado, use `sh deploy/hub.sh loja01 exec web python manage.py createsuperuser`. O admin e o Hub aceitam até dez tentativas de login por IP a cada dez minutos, incluindo as bem-sucedidas. O motor limpa diariamente os contadores expirados e as sessões vencidas.

A aplicação confia no HTTPS e no endereço do visitante que o proxy informa. O arquivo gerado substitui os cabeçalhos de origem. Preserve o vínculo da porta do Gunicorn a `127.0.0.1`. Para outras topologias de proxy ou CDN, revise [as exigências do Django](https://docs.djangoproject.com/en/5.2/ref/settings/#secure-proxy-ssl-header) e [os cabeçalhos do Caddy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy). As sessões são específicas do host. HSTS vale por um ano no domínio da instalação. O `check --deploy` pode emitir W005 e W021. A extensão da política a subdomínios e a inclusão em listas de preload dependem da política de DNS e HTTPS da organização. Não foram ativadas automaticamente.

## Ligar as integrações

1. Configure no arquivo privado apenas as credenciais do afiliado atendido. O WhatsApp inicia desativado. Para habilitá-lo, use `ACHADINHOS_WHATSAPP_PROVEDOR=evolution`, uma URL HTTPS acessível aos contêineres e uma instância exclusiva com a chave correspondente. Consulte o [guia do provedor](MOTOR_E_WHATSAPP.md). O Compose do Hub pressupõe que a Evolution já está instalada. O endereço `127.0.0.1` dentro do contêiner aponta para o próprio contêiner.
2. Para habilitar a extensão, carregue a versão atual no Chrome. Informe o ID de `chrome://extensions` em `ACHADINHOS_EXTENSAO_ID` e defina `ACHADINHOS_EXTENSAO_TOKEN` com pelo menos 32 caracteres aleatórios exclusivos. Sem os dois campos, a API fica desativada. Informe a origem HTTPS e o token no popup. A extensão pede [permissão somente para o domínio escolhido](https://developer.chrome.com/docs/extensions/reference/api/permissions).
3. Reaplique a configuração com `sh deploy/hub.sh loja01 up -d`. Confira a conta conectada, os grupos, os links e a revisão das ofertas. A troca de instância exige confirmar a conexão dos grupos novamente. Mantenha o envio pausado durante os testes.
4. Use `sh deploy/hub.sh loja01 exec web python manage.py rodar_motor --simular --uma-vez`. Para homologar o envio real, use um grupo autorizado de teste, confirme o destino e a atribuição do link e só depois habilite a automação desejada. A simulação não confirma entrega.

## Monitoramento e recuperação

| Serviço | Verificação e conduta |
|---|---|
| `web` | `GET /saude/` verifica a conexão e o vínculo da instalação. Em caso de erro, confira o domínio e o banco antes de retomar. |
| `motor` | `sh deploy/hub.sh loja01 exec web python manage.py saude_motor` verifica sinal nos últimos dois minutos, inclusive com pausa global. Uma consulta lenta pode atrasar o sinal. |
| `banco` | O teste usa `pg_isready`. Confira o espaço livre e o volume do cliente. |
| `backup` | Uma cópia é criada na partida e a cada 24 horas. O contêiner fica sem saúde após 26 horas sem sucesso. |
| `preparar` | É normal aparecer como encerrado com código zero. Erro de vínculo exige conferir a identidade do banco. |

Consulte `sh deploy/hub.sh loja01 logs --tail 80 motor web backup`. Os serviços persistentes têm política de reinício ao sair. Um estado `unhealthy` por si só exige investigação. Integre o endereço de saúde e o estado dos contêineres ao monitoramento da VPS. Para recuperar um motor parado, pause os envios pelo Hub, confira as tentativas incertas, execute `sh deploy/hub.sh loja01 restart motor` e verifique o sinal antes de retomar. O banco coordena a exclusão entre motores e tentativas por [travas consultivas de sessão](https://www.postgresql.org/docs/17/explicit-locking.html#ADVISORY-LOCKS). Use conexão direta ao banco, sem pool em modo transacional.

## Cópia e restauração

O serviço de backup armazena arquivos em formato customizado, verifica a listagem do conteúdo e mantém aproximadamente sete dias no volume privado. Uma falha do disco pode afetar dados e cópias locais. Exporte o volume e guarde cópias criptografadas fora da VPS. Para forçar e exportar um backup antes de atualizar, use um diretório privado fora do repositório.

```sh
umask 077
mkdir -p "$HOME/backups/loja01"
sh deploy/hub.sh loja01 exec -T backup sh /backup.sh agora
sh deploy/hub.sh loja01 cp backup:/backups/. "$HOME/backups/loja01/"
```

Ensaie a restauração em outra máquina isolada sem integrações, com a mesma identificação de cliente e domínio, um banco novo e vazio e sem iniciar o Hub. Ajuste `arquivo` para o arquivo exportado. O exemplo recusa um banco que já tenha tabelas da aplicação. O banco da operação deve permanecer intacto.

```sh
set -eu
arquivo="$HOME/backups/loja01/ARQUIVO.dump"
sh deploy/hub.sh loja01 up -d --wait banco
hubdb() { sh deploy/hub.sh loja01 exec -T banco "$@"; }
test "$(hubdb psql -U postgres -d achadinhos_loja01 -Atc "SELECT count(*) FROM pg_tables WHERE schemaname='public'")" = 0
hubdb pg_restore -U postgres --role=app_loja01 -d achadinhos_loja01 --no-owner --no-acl --single-transaction < "$arquivo"
hubdb psql -U postgres -d achadinhos_loja01 -v ON_ERROR_STOP=1 <<'SQL'
UPDATE catalogo_configuracaomotor SET pausa_global=true, servico_id='', servico_visto_em=NULL;
DELETE FROM django_session;
SELECT cliente, dominio FROM catalogo_instalacao;
SELECT estado, count(*) FROM catalogo_publicacao GROUP BY estado;
SQL
```

Confira os grupos, a fila e o histórico antes de permitir conexões externas. Caso seja necessário substituir a instalação original, mantenha o motor antigo desligado durante a transição. Concilie os envios feitos depois do backup para evitar duplicatas. Jamais use `down --volumes` em uma instalação real.
