# 명령과 옵션 참조

[English](REFERENCE.md) · **한국어**

[README](../README.ko.md)는 일반적인 사용 흐름을 다룹니다. 이 페이지에는 모든 명령과 옵션을 정리했습니다.

## 클라이언트 안에서 쓰는 하위 명령

Kiro CLI와 Claude Code는 `/moda-skill`을, Codex는 `$moda-skill`을 씁니다. "prepare moda-skill", "start the assessment",
"평가 시작해" 같은 자연어 요청도 동작합니다.

| 명령 | 설명 |
|---|---|
| `/moda-skill` | 현재 실행과 다음 단계 표시 |
| `/moda-skill prepare` | 클라이언트 안에서 스킬, MCP 서버, 보조 스킬을 설치하거나 점검 |
| `/moda-skill start [options]` | 계정을 확인하고, 평가 범위를 확정하고, 다섯 단계를 실행해 보고서 작성 |
| `/moda-skill status` | 최근 실행의 진행 상황을 단계별로 표시 |
| `/moda-skill resume` | 최근 실행을 끝나지 않은 첫 단계부터 이어서 진행 |
| `/moda-skill report` | 최근 실행의 `06-assessment`를 다시 렌더링(AI 사용량도 다시 읽음) |
| `/moda-skill doctor` | 사전 요구 사항, 스킬, AWS Knowledge MCP 연결, 세션의 모델 점검 |
| `/moda-skill version` / `help` | 설치된 버전 표시 / 명령 표 표시 |

## 시작 옵션

옵션은 순서와 관계없이 줄 수 있습니다. 지정한 항목은 범위 인터뷰에서 다시 묻지 않습니다.

| 옵션 | 뜻 | 예시 |
|---|---|---|
| `profile <name>` | 이번 실행에 쓸 AWS CLI 프로필 | `profile assessment` |
| `region <r>` | 평가할 리전(하나 또는 여러 개) | `region us-east-1` |
| `account <12 digits>` | 프로필이 가리켜야 하는 계정. 일치하지 않으면 실행을 중단 | `account 111122223333` |
| `workload <name>` | 워크로드 이름. 실행 폴더와 보고서에 쓰임 | `workload shopnow` |
| `stack <name>` \| `tag K=V` \| `account-wide` | 워크로드 범위를 정하는 방법: CloudFormation 스택, 태그, 계정 전체 | `tag Project=shopnow` |
| `ssm <instance-id,...>` \| `no-ssm` | 지정한 인스턴스에서 SSM Run Command로 호스트 점검, 또는 점검하지 않음 | `ssm i-0abc123` |
| `k8s <export.json>` | `k8s_export.sh`로 직접 만든 Kubernetes 내보내기 파일을 가져옴([안전 장치](SAFETY.ko.md#kubernetes-점검) 참고) | `k8s moda-k8s-export.json` |
| `k8s` with `ssm <instance-id>` | 확인을 받은 뒤 같은 고정 Kubernetes 내보내기를 SSM으로 그 호스트에서 실행 | `ssm i-0abc123 k8s` |
| `ara` \| `ara <path>[,<path>...]` | 에이전트 준비도(ARA). AWS Transform 관리형 Agentic Readiness Analysis의 43개 질문을 계정과 워크로드 저장소를 근거로 답하고, 보고서에 에이전트 준비도 페이지를 더함. 소스를 읽기 전에 범위 인터뷰에서 물음. 대상은 워크로드의 CodeCommit 저장소와 지정한 로컬 체크아웃([안전 장치](SAFETY.ko.md#에이전트-준비도-분석ara)). 소스가 없으면 코드로만 답할 수 있는 질문은 저장소가 필요하다고 표시하고 등급은 하한값이 됨. `<path>=<type>`으로 저장소 유형 지정(application, infrastructure-only, deployment-config, monorepo, library) | `ara` · `ara ~/src/orders-api,~/src/infra=infrastructure-only` |
| `ara-scope read-only\|write-enabled` | `ara`와 함께: 에이전트 접근 수준. 없으면 코드에서 추론하고, 소스가 없으면 read-only | `ara-scope write-enabled` |
| `lang <tag>` | 보고서 언어. 기본은 영어이며, 마지막에 한 번 번역 | `lang ko` |
| `write-ok "<reason>"` | 계정을 변경할 수 있는 프로필로 1단계에서 멈추지 않고 계속 진행. 적은 이유가 기록됨 | `write-ok "own sandbox account"` |
| `allow-no-guard "<reason>"` | 읽기 전용 가드 훅이 동작하지 않아도 시작. 적은 이유가 기록되고 마지막 메시지에 표시됨([안전 장치](SAFETY.ko.md#훅)) | `allow-no-guard "hooks disabled by policy"` |
| `use defaults` | 범위 인터뷰를 건너뛰고 기본값 사용 | `use defaults` |

```text
/moda-skill start profile assessment region us-east-1 workload shopnow tag Project=shopnow lang ko
```

## 터미널에서 쓰는 `moda-skill` 명령

| 명령 | 설명 |
|---|---|
| `moda-skill config --harness kiro\|claude\|codex` | 스킬을 프로젝트에 복사하고, AWS Knowledge MCP 서버를 추가하고, 보조 스킬을 내려받음 |
| `moda-skill doctor [--harness ...]` | 구성한 프로젝트 점검 |
| `moda-skill launch kiro\|claude\|codex --profile <name>\|--environment [--print] [-- <client args>]` | 에이전트가 실행하는 명령이 실행의 AWS 자격 증명만 보도록 클라이언트를 시작([안전 장치](SAFETY.ko.md#실행의-자격-증명만-보이게-클라이언트-시작하기)) |
| `moda-skill version` / `where` / `list` | 사용 중인 버전 / 그 설치 경로 / 설치된 버전 목록 |
| `moda-skill use <version>` / `rollback` | 사용할 버전 전환 / 이전 버전으로 되돌리기 |
| `moda-skill update [--from <zip>]` | 최신 릴리스를 설치하고 사용 중인 버전으로 지정 |
| `moda-skill uninstall --yes` | 설치된 버전과 실행 파일 제거. 프로젝트의 스킬은 남음 |

`config`의 옵션:

| 옵션 | 뜻 |
|---|---|
| `--no-hooks` | 기본으로 등록하는 읽기 전용 가드와 진행 확인 훅을 등록하지 않음. 이때 실행에는 시작 옵션 `allow-no-guard "<reason>"`이 필요 |
| `--update` | 수정하지 않은 이전 사본을 교체(`moda-translator` 에이전트는 수정한 경우에도 교체) |
| `--scope project\|user` | 프로젝트(기본값) 또는 홈 디렉터리에 설치 |
| `--project-root DIR` | 현재 폴더가 아닐 때의 프로젝트 폴더 |
| `--skip-mcp` / `--skip-companions` | MCP 설정 / 보조 스킬을 건드리지 않음 |
| `--dry-run` | 바뀔 내용만 표시 |

`config`는 프로젝트 밖(`--scope user`이면 홈 디렉터리 밖)은 바꾸지 않습니다. Kiro CLI에서는 보고서 번역을 실행하는
`moda-translator` 에이전트(`.kiro/agents/moda-translator.json`)도 설치합니다.

## 설치 스크립트 상세

설치 스크립트(`install.sh`, `install.ps1`)가 하는 일은 다음과 같습니다.

- 릴리스에서 `moda-skill-<version>.zip`과 `SHA256SUMS`를 내려받아 체크섬을 확인합니다.
- `~/.local/share/moda-skill/versions/<version>/`(Windows: `%LOCALAPPDATA%\moda-skill\versions\`)에 릴리스 압축을
  풉니다.
- `moda-skill` 실행 파일을 만듭니다. Unix에서는 `~/.local/bin/moda-skill`, Windows에서는
  `%LOCALAPPDATA%\moda-skill\bin` 아래의 `moda-skill.cmd`와 `moda-skill.ps1`입니다. Windows에서는 `-NoModifyPath`를
  지정하지 않는 한 그 폴더를 사용자 PATH에 추가합니다.
- Unix에서는 root 권한으로 실행되지 않고, Windows에서는 관리자 권한 창에서 실행하면 경고를 표시합니다.

오프라인 환경이나 다른 호스트에서 설치하는 방법:

- zip과 `SHA256SUMS`를 한 폴더에 두고 `sh install.sh --from moda-skill-<version>.zip`(Windows:
  `.\install.ps1 -From .\moda-skill-<version>.zip`)을 실행합니다.
- 또는 `VERSION`, zip, `SHA256SUMS`를 제공하는 미러를 지정합니다:
  `MODA_SKILL_BASE_URL=https://<your host>/path sh install.sh`.

설치한 뒤 `moda-skill` 명령을 찾지 못하면 `~/.local/share/moda-skill/current`(Windows:
`%LOCALAPPDATA%\moda-skill\current`)가 있는지 확인하고 설치 스크립트를 다시 실행해 주세요. 다운로드나 체크섬 확인에
실패하면 설치 스크립트가 원인을 알려 줍니다.

## 설치 스크립트 없이 사용하기

이 저장소를 복제하고 그 폴더에서 클라이언트를 엽니다. `.kiro/skills`, `.claude/skills`, `.agents/skills` 폴더에 렌더링된
`moda-skill` 진입 스킬과 설치 스킬이 이미 들어 있어서, 첫 프롬프트부터 `/moda-skill prepare`를 쓸 수 있습니다. Python
3.11 이상, AWS CLI v2, Git, Node.js 18 이상(PNG 내보내기용)이 필요합니다. [D2](https://d2lang.com)는 선택 사항입니다.
`diagram.py --d2`를 쓰면 다이어그램의 구조를 교차 확인하는 그림을 D2로 렌더링합니다. 인증은 SSO 프로필이나 임시 자격
증명으로 합니다. [aws-cli-setup](../skills/aws-cli-setup/SKILL.md)을 참고해 주세요. 자격 증명을 스스로 갱신하는
`assessment` 프로필을 포함한 CloudShell 사용법은 [CLOUDSHELL.md](CLOUDSHELL.md)에 있습니다.

릴리스 압축을 풀었거나 저장소를 복제한 폴더에는 부트스트랩 스킬 두 개(`moda-skill`, `aws-skills-install`)만 들어
있습니다. `/moda-skill start`는 먼저 다섯 단계 스킬이 있는지 확인하고, 없으면 그 폴더에서
`moda-skill config --harness <client>`를 실행하고 클라이언트를 다시 시작하라고 안내합니다. `~/.kiro/skills` 아래의 이전
사본으로 대신하지 마세요. 프로젝트에 설치한 스킬이 우선 적용되고, 오래된 전역 사본은 에이전트에 혼란만 줍니다.

## 실행 폴더

실행 한 번에 만들어지는 파일은 모두 폴더 하나에 남습니다.

```text
artifacts/<workload>/<UTC run id>/
  scope.json, run-metadata.json        confirmed scope; AI tool, model and usage
  01-setup/            account and permission verification
  02-toolkit/          MCP, renderer and tool checks
  03-as-is/            inventory, raw evidence, collection manifest
  03-supplementary/    follow-up reads (task definitions, images, scan findings, source manifests)
  03-kubernetes/       sanitized Kubernetes export (only with k8s)
  03-as-is-enriched/   the merged evidence the review reads
  04-review/           findings, scorecard, software.json, kubernetes.json, diagrams/
  04-agentic-readiness/  workload ARA report (services/<workload>/), per-repository reports, CodeCommit
                       sources (sources/), schema check, agentic-readiness.json (only with ara)
  05-modernization/    specialist reviews and diagrams, pathways, target diagram
  06-assessment/       assessment.html and assessment.md (English)
  06-assessment-ko/    the translated report, with lang ko
  localization-work/   translation plan and checks
```

## 에이전트 준비도(ARA)

`ara`를 주면 검토 단계와 현대화 단계 사이에 4a 단계가 실행됩니다.

1. 소스 읽기에 동의하면 `fetch_sources.py`가 워크로드의 CodeCommit 저장소를 읽기 전용으로 `04-agentic-readiness/sources/`에
   가져옵니다. 대상은 범위 안의 저장소와, 범위 안 파이프라인이 소스로 쓰는 CodeCommit 저장소입니다.
2. `ara.py plan`이 저장소 실행 목록(가져온 저장소와 로컬 체크아웃)과 워크로드 보고서 위치를 정합니다.
3. 저장소마다 서브에이전트 하나가 가져온 정의(`skills/aws-agentic-readiness/assets/upstream/`)를 실행해
   `<name>-ara-report.{md,json,html}`과 메타데이터 파일을 씁니다. 저장소가 두 개 이상이면 포트폴리오 보고서도 만듭니다.
4. `ara.py finish`가 43개 질문 각각을 계정(`assets/account-questions.json`이 질문과 검토 점검·수집 사실을 연결)과 저장소
   보고서로 답하고, 같은 계약 형식의 워크로드 보고서 `<workload>-ara-report.*`를 씁니다. 어느 한쪽에서라도 미흡하면
   발견 사항이 되며, 진입점의 인증과 속도 제한은 한쪽에만 통제가 있어도 충분합니다. 코드로만 답할 수 있는 질문은 저장소가
   없으면 저장소가 필요하다고 표시하고, 이때 등급은 하한값입니다.

보고서에는 **5 · 에이전트 준비도** 페이지가 추가됩니다. 등급, 판정 범위, BLOCKER, 질문별 근거(계정과 저장소, 발견 사항 ID와
증거 ID), ARA 보고서 링크가 들어갑니다. 저장소 보고서를 같은 저장소의 AWS Transform 실행과 비교하려면 다음을 실행합니다.

```bash
python3 skills/aws-agentic-readiness/scripts/ara.py compare --reference <atx>/<name>-ara-report.json \
  --candidate artifacts/<workload>/<run>/04-agentic-readiness/services/<name>/agentic-readiness-analysis/<name>-ara-report.json --markdown
```

고정한 정의를 옮기려면 `python3 skills/aws-agentic-readiness/scripts/sync_upstream.py --commit <sha>`를 실행한 뒤
`build_manifest.py`를 실행합니다. 상위 저장소의 구조가 바뀌었으면 동기화가 멈춥니다.

## 보고서 번역

보고서는 영어로 작성합니다. `lang ko`(또는 다른 언어 태그)를 주면 완성된 보고서를 마지막에 한 번 번역해
`06-assessment-ko/`에 만들고, 영어 보고서는 `06-assessment/`에 그대로 남습니다.

- 번역에는 깊은 추론보다 숫자와 용어를 정확히 지키는 일이 중요해서, 작은 모델을 낮은 effort로 씁니다. Claude Code는
  Claude Haiku 5.5(`moda-skill config`가 프로젝트 설정에서 `haiku`를 이 모델로 지정), Kiro CLI도 Claude Haiku 5.5(`moda-translator`
  에이전트)를 씁니다. Codex는 세션의 모델을 낮은 effort로 씁니다.
- 번역 검사기는 숫자나 식별자가 바뀐 번역, 피해야 할 용어, 영어로 남은 라벨, 여전히 영어처럼 읽히는 문장을
  거부합니다.
- 지정한 모델을 쓸 수 없으면 에이전트가 한 단계 큰 모델로 다시 시도합니다. Amazon Bedrock으로 Claude Code를 쓴다면
  계정에서 Claude Haiku 5.5를 활성화해 주세요.

## 평가 후 활용할 만한 요청

> Import the Service Screener result at `<path>/api-full.json` read-only and show it beside the
> local checks in the security chapter, then regenerate 06-assessment.

> Inspect instances `<i-...>` through SSM (inspect_host.py --execute). Do not collect source
> bodies, environment variable values, logs or database data.

> Import the Kubernetes export at `<path>/moda-k8s-export.json` and update the review and the report.

> Render the report again. *(`/moda-skill report`와 같습니다.)*

보고서 언어는 시작할 때 정합니다(`lang ko`). 영어로 시작한 실행도 나중에 "Write the report in Korean"이라고 요청해 번역할
수 있고, 영어 보고서는 `06-assessment/`에 그대로 남습니다.
