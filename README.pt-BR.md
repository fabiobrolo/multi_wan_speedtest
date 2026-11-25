# Multi WAN Speedtest & DDNS para Home Assistant

<p align="center">
  <img src="https://raw.githubusercontent.com/fabiobrolo/multi_wan_speedtest/main/custom_components/multi_wan_speedtest/brand/logo.png" alt="Multi WAN Speedtest & DDNS" width="320"/>
</p>

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/default)
[![Version](https://img.shields.io/badge/version-1.3.1-blue.svg)](https://github.com/fabiobrolo/multi_wan_speedtest/releases)
[![Home Assistant](https://img.shields.io/badge/home--assistant-2024.4%2B-brightgreen.svg)](https://www.home-assistant.io)

[🇺🇸 English](README.md) | [🇧🇷 Português](README.pt-BR.md)

---

Integração personalizada de alta confiabilidade para o **Home Assistant**, desenvolvida para executar testes de velocidade individuais e precisos através de múltiplas conexões de internet (dual-WAN, multi-WAN) utilizando **Roteamento Baseado em Políticas por Porta de Origem (PBR)** e gerenciar DDNS dinâmico independente para cada link a partir de um único servidor Home Assistant.

Projetada seguindo os **padrões arquiteturais Platinum do Home Assistant (HA 2024.4+ / 2026.x / Python 3.14)**, com tipagem estrita PEP 695 (`type MultiWanConfigEntry = ConfigEntry[MultiWanData]` via `entry.runtime_data`), `DataUpdateCoordinator[MultiWanRuntimeState]` tipado com `TypedDict`, dataclasses `EntityDescription` em todas as plataformas, descoberta 100% dinâmica do gateway (`via_device_id`), fluxos nativos de Reconfiguração (`reconfigure`) e Reautenticação (`reauth`), tolerância a falhas transitórias (`_consecutive_failures < 3`) e execução assíncrona não-bloqueante compatível com scripts em `mode: restart`.

---

## Índice
- [Melhorias Arquiteturais Recentes (v1.3.0)](#-melhorias-arquiteturais-recentes-v130)
- [Matriz de Compatibilidade de Hardware Homologado](#-matriz-de-compatibilidade-de-hardware-homologado)
- [Pré-requisitos: Usuário Dedicado / Token de API e Permissões](#-pré-requisitos-usuário-dedicado--token-de-api-e-permissões-recomendado)
- [Como Funciona](#como-funciona)
- [Principais Funcionalidades](#principais-funcionalidades)
- [DDNS Dinâmico Multiprovedor (Opcional)](#ddns-dinâmico-multiprovedor-opcional)
  - [Provedores DDNS Suportados](#provedores-ddns-suportados)
  - [Configuração Dinâmica Passo a Passo na UI](#configuração-dinâmica-passo-a-passo-na-ui)
  - [Detecção Inteligente de Mudança de IP](#detecção-inteligente-de-mudança-de-ip)
- [Guia de Configuração do Gateway (Roteamento Baseado em Políticas - PBR)](#guia-de-configuração-do-gateway-roteamento-baseado-em-políticas---pbr)
  - [Passo 1: Definir IP Estático para o Home Assistant](#passo-1-definir-ip-estático-para-o-home-assistant)
  - [Passo 2: Definir Faixas de Portas de Origem](#passo-2-definir-faixas-de-portas-de-origem)
  - [Passo 3: Criar Regras de Roteamento por Política (PBR)](#passo-3-criar-regras-de-roteamento-por-política-pbr)
  - [Compatibilidade com Roteadores e Firewalls](#compatibilidade-com-roteadores-e-firewalls)
- [Instalação](#-instalação)
- [Configuração](#configuração)
- [Entidades e Atributos](#entidades-e-atributos)
- [Ações / Serviços](#ações--serviços)
- [Exemplos de Automações](#exemplos-de-automações)
- [Exemplos de Cartões para o Dashboard Lovelace](#exemplos-de-cartões-para-o-dashboard-lovelace)

---

## 🚀 Melhorias Arquiteturais Recentes (v1.3.0)

1. **Arquitetura Padrão Platinum Home Assistant:**
   * Tipagem estrita PEP 695 (`type MultiWanConfigEntry = ConfigEntry[MultiWanData]`) via `entry.runtime_data` e estado estruturado `WanLinkState(TypedDict)` no `DataUpdateCoordinator`.
   * Uso padronizado de dataclasses `EntityDescription` (`SensorEntityDescription`, `BinarySensorEntityDescription`, `ButtonEntityDescription`) em todas as plataformas.
   * Fluxos nativos de `reconfigure` e `reauth` no `config_flow.py`, permitindo alterar a quantidade de WANs, faixas de portas, intervalos ou credenciais de DDNS diretamente pela interface do Home Assistant sem perder o histórico das entidades.
   * Tratamento assíncrono rigoroso de exceções (`ConfigEntryAuthFailed`, `ConfigEntryNotReady`, `ServiceValidationError` e `UpdateFailed`) com suporte completo a traduções via `translation_domain` e `translation_key`.

2. **Blindagem contra Indisponibilidade (`unavailable`) e Condições de Corrida:**
   * **Tolerância a Falhas Transitórias:** O `_async_update_data` contabiliza falhas consecutivas (`_consecutive_failures < 3`) mantendo o último estado válido antes de lançar `UpdateFailed`, garantindo que as entidades permaneçam disponíveis durante oscilações momentâneas.
   * **Ações Não-Bloqueantes (Compatível com `mode: restart`):** Acionamentos de botões (`button.wan_<id>_executar_speedtest`) e chamadas ao serviço (`multi_wan_speedtest.run_speedtest`) agendam a execução em background com debounce, protegida por `asyncio.shield(...)` e `asyncio.Lock()` por WAN. O cancelamento de um script em `mode: restart` (`asyncio.CancelledError`) jamais afeta o `last_update_success` ou derruba as entidades para `unavailable`.
   * **Retry Automático:** Cada teste de velocidade realiza novas tentativas automáticas em caso de falha transitória do servidor Speedtest antes de reportar queda de conectividade no link.

3. **Descoberta 100% Dinâmica do Gateway (Zero Hardcode):**
   * Localiza dinamicamente o roteador/gateway no Registro de Dispositivos do Home Assistant e vincula o dispositivo unificado `Multi WAN Speedtest` via `via_device_id`, herdando fabricante, modelo e versão de firmware reais sem nenhum endereço MAC, nome ou modelo fixo no código.

4. **Localização Completa (i18n) e Ícones Light/Dark:**
   * Paridade de 100% das chaves entre `strings.json`, `translations/en.json`, `translations/pt-BR.json` e `translations/pt.json`.
   * Conjunto completo de ícones e logos para modo claro e escuro (`icon.png`, `icon@2x.png`, `logo.png`, `logo@2x.png`, `dark_icon.png`, `dark_icon@2x.png`, `dark_logo.png`, `dark_logo@2x.png`) compatível com Home Assistant 2026.3+ e HACS.

---

## 📊 Matriz de Compatibilidade de Hardware Homologado

A tabela abaixo lista o modelo de hardware verificado e homologado no Home Assistant, com sua respectiva versão de firmware e status operacional das funcionalidades:

| Modelo do Gateway / Firmware | Roteamento PBR por Porta de Origem | Speedtest por WAN (1–5 Links) | Eficiência de Banda Contratada | Detecção de IP Público por WAN | Sincronização DDNS Multiprovedor | Sensor Binário de Conectividade | Vínculo Automático de Dispositivo (`via_device_id`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **TP-Link ER605 v1.0**<br>`1.3.2 Build 20251030 Rel.16640` | ✅ Suportado | ✅ Suportado | ✅ Suportado | ✅ Suportado | ✅ Suportado | ✅ Suportado | ✅ Suportado |

---

## 🔐 Pré-requisitos: Usuário Dedicado / Token de API e Permissões (Recomendado)

Antes de adicionar a integração ao Home Assistant (bem como integrações de gerência do roteador/gateway ou serviços DDNS), **recomenda-se fortemente a criação de um usuário ou token de API específico e dedicado para o Home Assistant**:

1. **Por que utilizar um usuário / token dedicado para a integração?**
   * Evita conflitos de sessão, limites de requisição (*rate-limit*) e bloqueios temporários de segurança (`HTTP 401` / *lockout* de conta ou IP) quando contas pessoais de administrador são acessadas simultaneamente pelo navegador web ou aplicativo móvel.
   * Facilita a auditoria nos logs do roteador/controladora e dos provedores de DNS, separando claramente as sincronizações automatizadas do Home Assistant de alterações manuais.
   * Permite revogar ou atualizar credenciais rapidamente pelo fluxo nativo de **Reautenticação (`reauth`)** sem afetar outros acessos.

2. **Permissões Necessárias no Equipamento e Serviços:**
   * **Gateway Multi-WAN / Controladora (ex.: TP-Link Omada Controller / Gateway):**
     * Configure as regras de **Policy-Based Routing (PBR)** no gateway associando a faixa de portas de origem de cada WAN (ex.: `51000–51099` para WAN 1, `51100–51199` para WAN 2) a partir do IP fixo do Home Assistant para a respectiva interface WAN física.
     * Caso utilize integração complementar do gateway no Home Assistant (como Omada Open API), crie um usuário/aplicação dedicado com permissão de **Leitura de Site e Dispositivos (Read-Only / Viewer)** para que o gateway seja registrado no Home Assistant e vinculado automaticamente via `via_device_id`.
   * **Provedores de DDNS (Quando o DDNS estiver ativado):**
     * **Cloudflare**: Crie um **API Token** dedicado (não utilize a Global API Key) restrito apenas à zona do domínio com a permissão **`Zone -> DNS -> Edit`**.
     * **No-IP / Dynu**: Crie uma **Chave DDNS / Senha de Atualização dedicada** (ou credencial de subconta/grupo) exclusiva para atualização de IP (`nic/update`), evitando expor a senha principal da conta.
     * **DuckDNS / Webhook Personalizado**: Utilize o token específico do subdomínio ou token Bearer restrito ao endpoint de atualização de DNS.

---

## Como Funciona

Testes de velocidade convencionais utilizam a rota padrão do sistema operacional. Em um ambiente com mais de um link de internet (multi-WAN), o roteador balanceia ou alterna as conexões automaticamente, impedindo que o Home Assistant escolha especificamente qual link físico testar.

**O Multi WAN Speedtest soluciona isso por meio do Roteamento por Porta de Origem:**
1. Ao rodar o teste para uma interface WAN, a integração vincula as conexões de saída a uma **faixa de portas de origem** exclusiva daquela WAN (ex.: `51000-51099` para WAN 1, `51100-51199` para WAN 2).
2. O roteador avalia a **porta de origem** do pacote através de uma regra de **Roteamento Baseado em Políticas (PBR)** e direciona o tráfego para o gateway da WAN física correspondente.
3. O isolamento de sockets por thread (`threading.get_ident()`) assegura que **apenas** os testes de velocidade utilizam essas portas, mantendo todo o tráfego regular do Home Assistant (nuvem, integrações, streaming) inalterado.

```
+-------------------------------------------------------------+
|                     Home Assistant                          |
|                                                             |
|  Speedtest WAN 1 (Portas de Origem: 51000-51099) -----------\ |
|  Speedtest WAN 2 (Portas de Origem: 51100-51199) -----------\ |
|  Tráfego Regular (Portas Efêmeras do Sistema) -------------\ | |
+------------------------------------------------------------\-\+
                                                              \ \
                                                    [ Roteador Multi-WAN ]
                                                               |
                     +-----------------------------------------+-----------------------------------------+
                     | Política: Origem 51000-51099 -> WAN 1   | Política: Origem 51100-51199 -> WAN 2   |
                     v                                         v                                         v
               [ Link WAN 1 ]                            [ Link WAN 2 ]                      [ Roteamento Padrão ]
```

---

## Principais Funcionalidades

- **Suporte Multi-WAN**: Monitore e teste de 1 a 5 links simultaneamente.
- **Inicialização Instantânea**: Restaura os valores anteriores imediatamente a partir do armazenamento local (`Store`) ao reiniciar o Home Assistant, sem atrasar o boot.
- **Dispositivo Unificado**: Todas as entidades pertencem ao dispositivo central `Multi WAN Speedtest`, vinculado automaticamente ao seu roteador gateway via `via_device_id`.
- **Eficiência de Banda Contratada**: Cálculo automático da eficiência percentual em relação à velocidade contratada de download e upload.
- **Sensores Binários de Conectividade**: Sensores nativos da classe `connectivity` indicam `on` (online) ou `off` (offline), facilitando alarmes de queda de link.
- **Serviço Sob Demanda Não-Bloqueante**: O serviço `multi_wan_speedtest.run_speedtest` permite disparar testes para um link específico ou para todos via automação ou botão com proteção total contra cancelamento (`mode: restart`).
- **DDNS Opcional Multiprovedor**: Detecta o IP público de cada WAN e pode atualizar provedores independentemente (DuckDNS, Cloudflare, No-IP, Dynu ou Webhook customizado).
- **Fluxos Completos de Configuração, Opções, Reconfiguração e Reautenticação**: A tela de configuração se adapta ao provedor selecionado, valida sobreposição de portas e exibe apenas os campos necessários com campos de senha/token mascarados.
- **Painel Limpo com Entidades de Diagnóstico Ocultas**: Informações técnicas internas (como o provedor DDNS ativo e a data/hora da última sincronização) são criadas como entidades de diagnóstico **desativadas por padrão**, não poluindo o painel e prontas para ativação caso desejado.

---

## DDNS Dinâmico Multiprovedor (Opcional)

Como cada interface WAN sai por uma operadora diferente, cada uma possui um IP público distinto. O Multi WAN Speedtest permite configurar DDNS de forma isolada por link:

### Provedores DDNS Suportados

| Provedor | Modalidade | Parâmetros Solicitados |
| :--- | :--- | :--- |
| **Desativado (Nenhum)** | DDNS inativo (padrão). Nenhuma requisição externa é feita. | Nenhum |
| **DuckDNS** | Subdomínios gratuitos (`seudominio.duckdns.org`) | **Subdomínio DuckDNS**, **Token** |
| **Cloudflare** | Domínios próprios gerenciados na Cloudflare (API v4) | **Nome do Registro A** (ex: `wan1.seudominio.com`), **Zone ID**, **API Token** *(permissão `Zone.DNS:Edit`)* |
| **No-IP** | Hostnames gratuitos e pagos No-IP | **Hostname**, **Usuário / E-mail**, **Senha** |
| **Dynu** | Domínios gratuitos e pagos Dynu | **Hostname**, **Usuário**, **Senha ou API Key** |
| **URL Personalizada / Webhook** | Qualquer endpoint HTTP que suporte template de URL | **URL de Atualização** com placeholder `{ip}` (ex: `https://meu-servidor.com/update?ip={ip}`) e **Token** opcional |

### Configuração Dinâmica Passo a Passo na UI
1. Na tela de cada WAN, escolha o provedor no menu suspenso traduzido.
2. Se escolher **Desativado (Nenhum)**, a etapa é concluída sem perguntas adicionais e avança para a próxima WAN.
3. Se escolher um provedor específico, uma tela exclusiva é aberta exibindo apenas os campos necessários.
4. Senhas e tokens de API utilizam o seletor `PASSWORD`, ficando mascarados por segurança.

### Detecção Inteligente de Mudança de IP
- **Sem Risco de Bloqueio**: A integração armazena o último IP público conhecido em memória e em disco. A atualização do DDNS é disparada **somente quando o IP público realmente mudar**, evitando limites de requisições ou bloqueios da conta.
- **Execução Assíncrona em Segundo Plano**: As chamadas HTTP de DDNS rodam em tarefas de background via `aiohttp`, sem travar a execução do teste de velocidade ou a interface.

---

## Guia de Configuração do Gateway (Roteamento Baseado em Políticas - PBR)

Para o roteamento funcionar, configure o seu roteador multi-WAN com regras de PBR que associem as portas de saída do Home Assistant aos respectivos links WAN.

### Passo 1: Definir IP Estático para o Home Assistant
No painel do roteador, vá em **Servidor DHCP** > **Reserva de IP** e fixe o IP do Home Assistant (ex.: `192.168.1.50`).

### Passo 2: Definir Faixas de Portas de Origem
Crie objetos de serviço ou faixas de portas sem sobreposição:
- **WAN 1**: Portas de Origem `51000 - 51099`
- **WAN 2**: Portas de Origem `51100 - 51199`
- *(WAN 3, 4, 5 se houver)*: Faixas consecutivas de 100 portas (ex.: `51200-51299`).

### Passo 3: Criar Regras de Roteamento por Política (PBR)

#### Regra WAN 1:
- **Origem**: IP do Home Assistant (`192.168.1.50`)
- **Porta de Origem**: `51000 - 51099`
- **Destino**: Qualquer (`0.0.0.0/0`), Qualquer Porta
- **Interface / Gateway de Saída**: **WAN 1**

#### Regra WAN 2:
- **Origem**: IP do Home Assistant (`192.168.1.50`)
- **Porta de Origem**: `51100 - 51199`
- **Destino**: Qualquer (`0.0.0.0/0`), Qualquer Porta
- **Interface / Gateway de Saída**: **WAN 2**

### Compatibilidade com Roteadores e Firewalls
- **TP-Link Omada (ER605 / ER7206 / ER8411)**: Em **Configurações** > **Transmissão** > **Roteamento de Políticas** (criando antes os grupos de portas em **Perfis** > **Grupos**), associe o IP do Home Assistant e o grupo de portas de origem (`51000-51099` -> `WAN1`, `51100-51199` -> `WAN/LAN1` ou `WAN2`).
- **pfSense / OPNsense**: **Firewall** > **Rules** > **LAN**. Crie regra com `Source Port: 51000-51099` e em **Advanced Options** > **Gateway** aponte para `WAN1_GW`. Repita para a WAN 2.
- **Mikrotik RouterOS**: **IP** > **Firewall** > **Mangle** (`protocol=tcp src-port=51000-51099 action=mark-routing new-routing-mark=to_wan1`). Em **IP** > **Routes**, associe a marca de roteamento ao gateway da WAN 1.
- **UniFi Gateways**: **Settings** > **Routing** > **Policy-Based Routing**. Associe o IP do Home Assistant e as portas à WAN correspondente.

---

## 📦 Instalação

### Via HACS (Recomendado)
1. Certifique-se de que o [HACS](https://hacs.xyz/) está instalado no seu Home Assistant.
2. Abra o **HACS** -> clique nos três pontos no canto superior direito -> selecione **Repositórios personalizados**.
3. Insira a URL do repositório: `https://github.com/fabiobrolo/multi_wan_speedtest`
4. Selecione a categoria: **Integração**.
5. Clique em **Adicionar**, localize **Multi WAN Speedtest & DDNS** e clique em **Baixar**.
6. Reinicie o Home Assistant.

### Instalação Manual
1. Copie a pasta `custom_components/multi_wan_speedtest` para o diretório `/config/custom_components/` do Home Assistant.
2. Reinicie o Home Assistant.

---

## Configuração

### Configuração Inicial (Config Flow)
1. Vá em **Configurações** > **Dispositivos e Serviços**.
2. Clique em **Adicionar Integração** e pesquise por **Multi WAN Speedtest & DDNS**.
3. **Passo 1: Configurações Globais**:
   - **Número de interfaces WAN**: Quantidade de links WAN monitorados (`1` a `5`).
   - **Intervalo de Teste (minutos)**: Intervalo entre testes automáticos (`5` a `1440` minutos, padrão: `30`).
4. **Passo 2: Configuração por WAN** (repete para cada WAN):
   - **Identificador Interno**: ID único (ex.: `wan1`, `wan2`).
   - **Nome de Exibição**: Nome amigável do link.
   - **Porta de Origem (Início / Fim da faixa)**: Faixa de portas exclusiva correspondente à regra PBR do roteador (`1024`–`65535`, ex.: `51000` a `51099`).
   - **Download / Upload Contratado (Mbps)**: Velocidades contratadas para cálculo de eficiência.
   - **Provedor DDNS** *(Opcional)*: Selecione `none`, `duckdns`, `cloudflare`, `noip`, `dynu` ou `custom`.

### Edição de Opções e Reconfiguração
Clique em **Configurar** (ou **Reconfigurar** no menu de três pontos) a qualquer momento para ajustar a quantidade de WANs, intervalos, faixas de portas, velocidades contratadas ou credenciais de DDNS.

---

## Entidades e Atributos

### Sensores Principais de Métricas
| Sensor (`translation_key`) | Formato de Entity ID | Unidade / Classe | Descrição |
| :--- | :--- | :--- | :--- |
| `down_mbps` | `sensor.wan_<id>_download` | Mbit/s (`data_rate`) | Velocidade de download aferida |
| `up_mbps` | `sensor.wan_<id>_upload` | Mbit/s (`data_rate`) | Velocidade de upload aferida |
| `ping` | `sensor.wan_<id>_ping` | ms (`duration`) | Latência para o servidor de teste |
| `perf_down` | `sensor.wan_<id>_eficiencia_download` | % | `(download_medido / download_contratado) * 100` |
| `perf_up` | `sensor.wan_<id>_eficiencia_upload` | % | `(upload_medido / upload_contratado) * 100` |
| `last_updated` | `sensor.wan_<id>_ultima_atualizacao` | `timestamp` | Data e hora do último teste concluído |

### Sensores de Diagnóstico e DDNS (Ocultos por Padrão)
| Sensor (`translation_key`) | Categoria / Classe | Status Padrão | Descrição |
| :--- | :--- | :--- | :--- |
| `external_ip` | Diagnóstico | Desativado | Endereço IPv4 público detectado |
| `isp` | Diagnóstico | Desativado | Nome da operadora do link |
| `server` | Diagnóstico | Desativado | Nome e local do servidor de teste |
| `ddns_provider` | Diagnóstico | Desativado | Nome do provedor DDNS configurado |
| `ddns_last_update` | `timestamp` / Diagnóstico | Desativado | Data e hora da última sincronização bem-sucedida de IP |

### Sensores Binários e Botões
- `binary_sensor.multi_wan_speedtest_<id>_conectividade`: Conectividade do link (`on` quando online, `off` em caso de falha após retries).
- `button.wan_<id>_executar_speedtest`: Dispara um teste imediato não-bloqueante exclusivo para o link correspondente.

---

## Ações / Serviços

### `multi_wan_speedtest.run_speedtest`
Agenda imediatamente o teste de velocidade em segundo plano de forma não-bloqueante.

#### Parâmetros:
- `wan_id` *(opcional)*: ID do link (ex: `"wan1"`). Se omitido, todos os links são testados em sequência.
- `entry_id` *(opcional)*: ID da entrada de configuração quando há múltiplas instâncias.

```yaml
action: multi_wan_speedtest.run_speedtest
data:
  wan_id: "wan1"
```

---

## Exemplos de Automações

### 1. Alerta de Mudança de IP Público e Atualização do DDNS
*(Requer habilitar o sensor de diagnóstico `external_ip`)*
```yaml
alias: "Alerta: IP Público Alterado (DDNS Atualizado)"
trigger:
  - platform: state
    entity_id:
      - sensor.wan_wan1_ip_externo
      - sensor.wan_wan2_ip_externo
condition:
  - condition: template
    value_template: >
      {{ trigger.from_state is not none and trigger.to_state is not none and
         trigger.from_state.state not in ['unavailable', 'unknown', ''] and
         trigger.to_state.state not in ['unavailable', 'unknown', ''] and
         trigger.from_state.state != trigger.to_state.state }}
action:
  - action: notify.persistent_notification
    data:
      title: "IP Público Alterado"
      message: >
        O link {{ trigger.to_state.name }} mudou de IP: de {{ trigger.from_state.state }} para {{ trigger.to_state.state }}.
        O DDNS foi sincronizado com sucesso!
```

### 2. Alerta de Queda de Link
```yaml
alias: "Alerta: Link WAN Fora do Ar"
trigger:
  - platform: state
    entity_id:
      - binary_sensor.multi_wan_speedtest_wan1_conectividade
      - binary_sensor.multi_wan_speedtest_wan2_conectividade
    to: "off"
    for:
      minutes: 2
action:
  - action: notify.persistent_notification
    data:
      title: "Link WAN Offline"
      message: "O link {{ trigger.to_state.name }} está inacessível!"
```

---

## Exemplos de Cartões para o Dashboard Lovelace

```yaml
type: vertical-stack
cards:
  - type: entities
    title: Multi WAN Speedtest & DDNS
    entities:
      - entity: binary_sensor.multi_wan_speedtest_wan1_conectividade
        name: WAN 1 Status
      - entity: sensor.wan_wan1_download
        name: Download
      - entity: sensor.wan_wan1_upload
        name: Upload
      - entity: sensor.multi_wan_speedtest_wan1_provedor_ddns
        name: Provedor DDNS
      - entity: sensor.multi_wan_speedtest_wan1_ultima_atualizacao_ddns
        name: Última Sincronização DDNS
      - entity: button.wan_wan1_executar_speedtest
        name: Testar WAN 1
      - type: divider
      - entity: binary_sensor.multi_wan_speedtest_wan2_conectividade
        name: WAN 2 Status
      - entity: sensor.wan_wan2_download
        name: Download
      - entity: sensor.wan_wan2_upload
        name: Upload
      - entity: sensor.multi_wan_speedtest_wan2_provedor_ddns
        name: Provedor DDNS
      - entity: sensor.multi_wan_speedtest_wan2_ultima_atualizacao_ddns
        name: Última Sincronização DDNS
      - entity: button.wan_wan2_executar_speedtest
        name: Testar WAN 2
```

