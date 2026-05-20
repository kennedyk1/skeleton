# MTw Awinda parameter tables

Fontes usadas:

- `docs/MTw_Awinda_User_Manual.pdf`
- `docs/MT_Low-Level_Documentation.pdf`
- `docs/python_examples/*.py`
- API instalada `xsensdeviceapi 2022.2.0`

## Config local: devices.yaml

| Campo | Uso | Valores possiveis | Default |
|---|---|---|---|
| `id_prefix` | Prefixo comum dos MTw usados pelo projeto | string, ex. `00B4F4` | nao informado pela documentacao |
| `devices[].suffix` | Final do ID do MTw | string hexadecimal, ex. `B0` | nenhum |
| `devices[].tag` | Nome curto para codigo/exportacao | string, ex. `HEAD` | nenhum |
| `devices[].name` | Nome humano para UI/log | string, ex. `B0 HEAD MTw` | nenhum |
| `devices[].required` | Bloqueia inicio da gravacao se ausente | `true` ou `false` | decisao do projeto |

## Wireless master / Awinda Station

| Parametro | Leitura/configuracao em Python | Valores possiveis | Default documentado | Fonte |
|---|---|---|---|---|
| Station conectada | `XsScanner_scanPorts()`, `XsPortInfo.deviceId().isWirelessMaster()` | encontrada / nao encontrada | n/a | Python SDK + exemplo MTw C++ |
| Porta | `XsPortInfo.portName()` | porta do SO, ex. `/dev/ttyUSB*` | n/a | Python SDK |
| Baudrate | `XsPortInfo.baudrate()`, `XsDevice.serialBaudRate()` | 460k8, 230k4, 115k2, 76k6, 57k6, 38k4, 28k8, 19k2, 14k4, 9k6, 4k8 | 115k2 apos restore communication | Low-Level, baudrate table |
| Product code | `XsDevice.productCode()` | string do dispositivo | n/a | Python SDK |
| Device ID | `XsDevice.deviceId().toXsString()` | ID Xsens | n/a | Python SDK |
| Radio ligado | `XsDevice.isRadioEnabled()` | `true` / `false` | nao informado | Python SDK |
| Canal de radio | `XsDevice.enableRadio(channel)`, `XsDevice.radioChannel()` | canal IEEE 802.15.4; manual recomenda `11`, `15`, `20`, `25` quando ha WiFi | nao informado | Awinda manual 6.6.2-6.6.4 |
| Update rate | `XsDevice.supportedUpdateRates()`, `XsDevice.setUpdateRate(hz)`, `XsDevice.updateRate()` | consultar no hardware; maximo depende da quantidade de MTw | um nivel abaixo do maximo disponivel | Awinda manual 6.6.6 |
| MTw aceito/rejeitado | `XsDevice.setDeviceAccepted()`, `XsDevice.setDeviceRejected()` | aceito / rejeitado | nao informado | Awinda manual 6.6.5 + Python API |
| RSSI / sinal | `XsDevice.lastKnownRssi()`, `XsDataPacket.rssi()` | dBm | n/a | Awinda manual 6.12 |
| Bateria | `XsDevice.requestBatteryLevel()`, `XsDevice.batteryLevel()` | API expoe nivel de bateria; unidade nao aparece nos PDFs locais | n/a | Python API |
| Estado do dispositivo | `XsDevice.deviceState()` | `Config`, `Measurement`, `WaitingForRecordingStart`, `Recording`, `FlushingData`, etc. | n/a | Python API |
| Gravando | `XsDevice.isRecording()` | `true` / `false` | `false` antes de iniciar | Python SDK |
| Arquivo de log | `createLogFile()`, `closeLogFile()`, `logFileName()` | caminho `.mtb` | nenhum | Python examples |

## Update rate MTw/Awinda

| Quantidade de MTw | Maximo documentado | Slots de retransmissao | Default documentado |
|---:|---:|---:|---|
| 1-5 | 120 Hz | 2 | um nivel abaixo do maximo |
| 6-9 | 100 Hz | 2 | um nivel abaixo do maximo |
| 10 | 80 Hz | 3 | um nivel abaixo do maximo |
| 11-20 | 60 Hz | 4 | um nivel abaixo do maximo |
| 21-32 | 40 Hz | 1 | um nivel abaixo do maximo |

Nota: para a interface Python, o valor correto deve vir de `supportedUpdateRates()`. Com muitos MTw, usar o maximo reduz ou remove retransmissoes.

## Dados que podem ser lidos dos MTw

| Dado | XDI / metodo Python | Unidade / formato | Valores possiveis | Default |
|---|---|---|---|---|
| Packet counter | `XDI_PacketCounter`, `packet.packetCounter()` | inteiro U2; exportacao informa wrap em 65535 | contador por pacote | sempre exportado no MT Manager |
| Sample time fine | `XDI_SampleTimeFine`, `packet.sampleTimeFine()` | ticks de 10 kHz | U4 | se configurado |
| Sample time coarse | `XDI_SampleTimeCoarse`, `packet.sampleTimeCoarse()` | segundos | U4 | se configurado |
| UTC time | `XDI_UtcTime`, `packet.utcTime()` | ano, mes, dia, hora, min, seg, ns, flags | estrutura UTC | se configurado |
| Status word | `XDI_StatusWord`, `packet.status()` | 32 bits | ver tabela Status Word | recomendado/configuravel |
| RSSI | `XDI_Rssi`, `packet.rssi()` | dBm | intensidade recebida pelo Master | se configurado/exportado |
| Aceleracao | `XDI_Acceleration`, `packet.calibratedAcceleration()` | m/s2, vetor xyz | float/fixed conforme formato | se configurado |
| Aceleracao livre | `XDI_FreeAcceleration`, `packet.freeAcceleration()` | m/s2, vetor xyz | aceleracao sem gravidade | se configurado |
| Velocidade angular | `XDI_RateOfTurn`, `packet.calibratedGyroscopeData()` | rad/s, vetor xyz | float/fixed conforme formato | se configurado |
| Campo magnetico | `XDI_MagneticField`, `packet.calibratedMagneticField()` | unidade arbitraria; campo Xsens normalizado para 1 | vetor xyz | se configurado |
| Pressao | `XDI_BaroPressure`, `packet.pressure()` | Pa | pressao atmosferica | se configurado |
| Incremento de velocidade SDI | `XDI_DeltaV`, `packet.velocityIncrement()` | m/s, vetor xyz | integrado no intervalo SDI | se configurado |
| Incremento de orientacao SDI | `XDI_DeltaQ`, `packet.orientationIncrement()` | quaternion unitario | `w,x,y,z` | se configurado |
| Orientacao quaternion | `XDI_Quaternion`, `packet.orientationQuaternion()` | quaternion unitario | `q0,q1,q2,q3` | orientacao e default no MT Manager |
| Orientacao Euler | `XDI_EulerAngles`, `packet.orientationEuler()` | graus | roll `[-180,180]`, pitch `[-90,90]`, yaw `[-180,180]` | se configurado |
| Matriz de rotacao | `XDI_RotationMatrix`, `packet.orientationMatrix()` | matriz 3x3 | DCM | se configurado |
| Temperatura interna | `XDI_Temperature`, `packet.temperature()` | Celsius | float/fixed conforme formato | aparece no Low-Level; nao listado na tabela de exportacao MTw |
| Raw sensor data | `XDI_Raw*`, `packet.raw*()` | leituras brutas | depende do produto | nao confirmado para MTw no manual Awinda |

## Dados gerais do protocolo que nao sao MTw comum

| Dado | XDI | Observacao |
|---|---|---|
| Latitude/longitude | `XDI_LatLon` | para produtos com GNSS, nao MTw Awinda |
| Altitude | `XDI_AltitudeEllipsoid` | para produtos com GNSS/baro conforme produto |
| Velocity XYZ | `XDI_VelocityXYZ` | para produtos com GNSS/INS; diferente de `DeltaV` SDI |
| GNSS PVT | `XDI_GnssPvtData` | nao MTw |
| GNSS satellite info | `XDI_GnssSatInfo` | nao MTw |

## Configuracao de output MTData2

| Parametro | Como configurar | Valores possiveis | Default documentado |
|---|---|---|---|
| Lista de outputs | `XsOutputConfigurationArray` + `XsDevice.setOutputConfiguration()` | ate 32 identificadores XDI | depende do produto |
| Frequencia por output | `XsOutputConfiguration(XDI_*, hz)` | Hz; `0` ou `0xFFFF` seleciona frequencia maxima | apos restore: 100 Hz |
| Timestamp/status frequency | incluso na output config | frequencia ignorada; dispositivo usa `0xFFFF` | n/a |
| Precisao | bits de formato XDI | `0x0 Float32`, `0x1 Fp1220`, `0x2 Fp1632`, `0x3 Float64` | nao informado |
| Sistema de coordenadas | bits de formato XDI | `0x0 ENU`, `0x4 NED`, `0x8 NWU` | MTw manual: X norte magnetico, Y oeste, Z cima |

## Maximos gerais de output citados no Low-Level

| Grupo | XDI | Maximo citado | Observacao |
|---|---|---:|---|
| Temperatura | `XDI_Temperature` | 1 Hz | geral XDI |
| Orientacao | `XDI_Quaternion`, `XDI_EulerAngles`, `XDI_RotationMatrix` | 400 Hz | MTi-2/3/7: 100 Hz; MTw limitado pelo update rate wireless |
| Pressao | `XDI_BaroPressure` | 50 Hz | geral XDI |
| Aceleracao | `XDI_Acceleration`, `XDI_DeltaV`, `XDI_FreeAcceleration` | 400 Hz | MTw limitado pelo update rate wireless |
| Velocidade angular | `XDI_RateOfTurn`, `XDI_DeltaQ` | 400 Hz | MTw limitado pelo update rate wireless |
| Magnetico | `XDI_MagneticField` | 100 Hz | geral XDI |
| Raw sensor | `XDI_Raw*` | 2000 Hz | depende do produto; nao assumir MTw |
| Status | `XDI_StatusWord`, `XDI_StatusByte` | por pacote | frequencia ignorada |

## Sincronizacao Awinda Station

| Parametro | Valores possiveis | Default documentado | Observacao |
|---|---|---|---|
| Quando configurar | antes da wireless configuration | n/a | nao e possivel mudar sync durante conexao wireless |
| Sync In actions | Start Recording, Stop Recording, Reset Timer, Trigger Indication | disabled | manual Awinda |
| Sync In line | Line 1 ou Line 2 | disabled | BNC da Awinda Station |
| Sync In polarity | Rising edge, Falling edge, Rising and falling | disabled | Low-Level: `0` desabilita, `1` rising, `2` falling, `3` both |
| Trigger once | `0` multiple, `1` once | nao informado | nao recomendado para varias gravacoes |
| Skip first | inteiro | `0` se nao configurado | pula eventos iniciais |
| Skip factor | inteiro | `0` se nao configurado | pula eventos entre acoes |
| Delay / clock period | `0..60000` em unidades de 100 us | nao informado | Low-Level |
| Sync Out actions | Start Recording, Stop Recording, Go to Operational, Interval Transition Measurement, Interval Transition Recording | disabled | manual Awinda |
| Sync Out line | Line 1 ou Line 2 | disabled | BNC da Awinda Station |
| Sync Out polarity | Positive pulse, Negative pulse, Toggle/Both | disabled | Low-Level: `0` desabilita, `1` positive, `2` negative, `3` toggle |
| Pulse width | `0` infinito; ate 99 ms no manual | nao informado | Low-Level usa unidades de 100 us |
| Offset | `-30000..30000` em unidades de 100 us | nao informado | Low-Level |

## Orientation reset

| Codigo | XDA/Python | Significado | Default |
|---:|---|---|---|
| `0` | `resetOrientation(0)` | store current settings em config mode | object alignment factory: matriz identidade |
| `1` | `resetOrientation(XRM_Heading)` | heading reset | n/a |
| `3` | `resetOrientation(XRM_Inclination)` / `XRM_Object` | object/inclination reset | n/a |
| `4` | `resetOrientation(XRM_Alignment)` | heading + inclination reset | n/a |
| `5` | `resetOrientation(XRM_DefaultHeading)` | default heading | n/a |
| `6` | `resetOrientation(XRM_DefaultInclination)` | default inclination | n/a |
| `7` | `resetOrientation(XRM_DefaultAlignment)` | default alignment | n/a |

## Status Word MTw

| Bits | Campo | Valores |
|---|---|---|
| 0 | Selftest | `1` esperado quando sistema esta rodando/comunicando |
| 1 | Filter Valid | `1` filtro confiavel; `0` filtro nao confiavel/incompleto |
| 2 | GPS fix | nao usado por MTw |
| 3:4 | NoRotationUpdate Status | `11` rodando, `10` rotacao detectada/erro, `01` completo com amostras rejeitadas, `00` completo sem erro |
| 5 | Timestamp GPS synced | flag |
| 6 | Timestamp clock synced | flag |
| 7 | On/Off | flag |
| 8 | Clip Acc X | `1` clipping no acelerometro X |
| 9 | Clip Acc Y | `1` clipping no acelerometro Y |
| 10 | Clip Acc Z | `1` clipping no acelerometro Z |
| 11 | Clip Gyr X | `1` clipping no giroscopio X |
| 12 | Clip Gyr Y | `1` clipping no giroscopio Y |
| 13 | Clip Gyr Z | `1` clipping no giroscopio Z |
| 14 | Clip Mag X | `1` clipping no magnetometro X |
| 15 | Clip Mag Y | `1` clipping no magnetometro Y |
| 16 | Clip Mag Z | `1` clipping no magnetometro Z |
| 17:18 | Reserved | reservado |
| 19 | Clipping Indication | `1` se algum bit 8:16 esta ativo |
| 20 | Reserved | reservado |
| 21 | SyncIn Marker | `1` quando SyncIn e detectado |
| 22 | SyncOut Marker | `1` quando SyncOut esta ativo |
| 23:25 | Filter Mode | nao usado por MTw |
| 26:31 | Reserved | reservado |

## Defaults de fabrica/restauracao citados

| Propriedade | Default |
|---|---|
| Location ID | `0` |
| Object alignment | matriz identidade |
| Magnetic calibration | calibracao de fabrica |
| Output frequency apos restore communication | 100 Hz |
| Baudrate apos restore communication | 115k2 bps |
| Output skip factor apos restore communication | `0` |
| SyncIn apos restore communication | disabled |
| SyncOut apos restore communication | disabled |
| Error mode apos restore communication | `1` |

## Sequencia minima para a interface Python

| Etapa | API principal | Condicao de sucesso |
|---|---|---|
| Escanear station | `XsScanner_scanPorts()` | existe porta com `isWirelessMaster()` |
| Abrir station | `control.openPort(port, baudrate)` | retorna `true` |
| Entrar em config | `master.gotoConfig()` | retorna `true` |
| Configurar update rate | `supportedUpdateRates()` + `setUpdateRate()` | valor escolhido esta na lista suportada |
| Ativar radio | `disableRadio()` se necessario, depois `enableRadio(channel)` | retorna `true` |
| Esperar MTw | callback `onConnectivityChanged` ou `control.deviceIds()` | todos `required: true` conectados |
| Entrar em measurement | `master.gotoMeasurement()` | retorna `true` |
| Anexar callbacks MTw | `mtw.addCallbackHandler()` | todos MTw ativos com callback |
| Iniciar gravacao | `createLogFile()`, `startRecording()` | `isRecording() == true` |
| Ler pacotes | `onLiveDataAvailable()` + `XsDataPacket` | pacote contem os campos configurados |
| Parar | `stopRecording()`, `closeLogFile()`, `gotoConfig()`, `disableRadio()` | retorna `true` |
