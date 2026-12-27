# AWS Modernization Assessment Skills

[English](README.md) · **한국어**

**데모 보고서:** [한국어](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-ko.html) · [영어](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-en.html) (데모 워크로드 `shopnow`, 식별자 마스킹)

AWS 워크로드 하나를 현대화 관점에서 평가하는 에이전트 스킬입니다. Kiro CLI, Claude Code, Codex 중 하나에 설치하고
계정과 워크로드를 알려 주면 HTML 보고서 한 부가 나옵니다. 보고서에는 현재 아키텍처, Well-Architected 검토, 현대화
제언과 각 판단의 근거가 담깁니다.

> **운영 환경용이 아닌 샘플 코드입니다.** 실제 환경에 쓰기 전에 보안, 법무, 컴플라이언스 담당 부서와 함께 검토하시고,
> 평가 권한을 받은 계정에서만 실행해 주세요. 보고서는 AI의 도움을 받아 작성한 초안입니다.

## 한눈에 보기

| | |
|---|---|
| **실행 환경** | Kiro CLI, Claude Code, Codex |
| **준비할 것** | AWS 계정의 읽기 전용 역할, 평가할 워크로드(태그 또는 스택), 리전 |
| **결과물** | `assessment.html`(5페이지)과 보고서의 근거가 된 수집 폴더 |
| **소요 시간** | 테스트에서 35~41분([자세히](#비용과-소요-시간)) |
| **AI 비용** | 테스트에서 실행 한 번에 약 $3.5~$35. 사용하는 모델과 분석할 워크로드의 규모에 따라 달라짐. 대략적인 수치이며 가격은 바뀔 수 있음([자세히](#비용과-소요-시간)) |
| **AWS 접근** | 읽기 전용. S3 객체, 데이터베이스 행, 시크릿 값 같은 데이터 내용은 읽지 않음([자세히](#보안과-데이터)) |

## 활용 예

| 상황 | 주로 쓰는 분 | 먼저 볼 곳 |
|---|---|---|
| 현대화를 계획하거나 워크로드 담당자와 첫 논의를 준비할 때 | 솔루션즈 아키텍트, 파트너 | 핵심 요약의 현대화 방향과 상위 다섯 가지 제언 |
| 운영 중인 워크로드의 위험(단일 장애 지점, 지원 종료 런타임, 알려진 취약점)을 점검할 때 | SRE, DevOps 엔지니어 | Well-Architected 영역, 소프트웨어와 이미지 |
| 변경, 마이그레이션, 인수인계 전에 인프라 현황을 파악할 때 | 인프라 운영 담당자 | 현재 아키텍처 다이어그램과 리소스 구성 |
| 목표 아키텍처를 고를 때 | 아키텍트 | 다섯 분야 전문가 검토와 목표 아키텍처 |

## 결과물

- **보고서 한 부, 다섯 페이지.** 핵심 요약, 현재 아키텍처, Well-Architected 영역, 현대화 제언, 부록으로 구성됩니다.
  보고서는 영어로 작성되며, `lang ko`(또는 다른 언어)를 주면 번역본이 함께 만들어집니다.
- **실제 구성으로 그린 다이어그램.** VPC마다 그림 하나씩, 가용 영역과 서브넷별로 배치하고 단일 장애 지점을 표시합니다.
  모델이 아니라 코드가 수집한 구성으로 그립니다.
- **근거를 따라갈 수 있는 판단.** 점검 결과마다 리소스와 근거 파일이 적혀 있습니다. 구성만으로 판단할 수 없는 항목은
  추정하지 않고 "확인 필요"로 표시합니다.
- **실행할 때마다 같은 사실.** 수집, 점검, 등급 산정, 다이어그램, 렌더링은 스크립트가 맡고, 분석과 작성은 에이전트가
  맡습니다.

## 데모

![핵심 요약: 평가 대상, 핵심 문제·미충족 항목·주의 항목·확인 필요 항목 수, 일곱 가지 현대화 방향 한눈에 보기](docs/img/ko/report-at-a-glance.png)

![확인한 구성으로 그린 현재 구성: VPC마다 그림 하나와 리전 서비스 그림 하나를 다이어그램 위 칩으로 골라 보기. 가용 영역과 서브넷별 리소스 배치, 보안 그룹 테두리, 단일 장애 지점 표시](docs/img/ko/report-current-architecture.png)

![Specialist SA Agent의 검토: 지금 보이는 것, 지금은 하지 않을 것과 그 이유, 현재 상태·제안하는 변경·기대 효과가 붙은 제언](docs/img/ko/report-specialist.png)

데모 워크로드 `shopnow`(CloudFormation 스택 7개, 리소스 71개)를 Claude Code로 평가한 화면입니다. 보고서 전체는
브라우저에서 바로 볼 수 있습니다: [한국어](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-ko.html) ·
[영어](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-en.html)
(파일은 [docs/examples](docs/examples)에 있으며, 계정·사용자·리소스·네트워크 식별자는 예시 값으로 바꿨습니다).

| 페이지 | 내용 |
|---|---|
| 1 · 핵심 요약 | 평가 범위, 일곱 가지 현대화 방향, 상위 다섯 가지 제언, Well-Architected 요약, 사용한 AI 도구와 모델 |
| 2 · AS-IS 아키텍처 | 현재 아키텍처, 수집 범위, 리소스 구성, 소프트웨어와 이미지, Kubernetes 워크로드(`k8s` 지정 시) |
| 3 · Well-Architected 영역 | 영역별 등급, 핵심 문제, 미충족·주의 항목, 확인 질문, 가져온 [Service Screener](skills/aws-architecture-review/references/service-screener.md) 결과 |
| 4 · 현대화 제언 | 다섯 Specialist SA Agent의 검토, 종합 목표 아키텍처, 방향별 권고 이유 또는 보류 이유 |
| 부록 | 근거, 평가 방법, 전체 점검 결과, 참고 자료, 용어 |

## 빠른 시작

화면이 있는 단계별 가이드: [Kiro CLI](docs/guides/kiro-cli.ko.md) · [Claude Code](docs/guides/claude-code.ko.md) · [Codex](docs/guides/codex.ko.md).
모든 명령과 옵션: [참조 문서](docs/REFERENCE.ko.md).

### 1. 설치

Python 3.11 이상과 `curl`이 필요합니다.

```bash
# macOS, Linux, WSL or AWS CloudShell
curl -fsSL https://github.com/aws-samples/sample-modernization-assessment-skills-for-aws/releases/latest/download/install.sh | sh
```

```powershell
# Windows, PowerShell 5.1 or 7 (a normal window, not "Run as administrator")
irm https://github.com/aws-samples/sample-modernization-assessment-skills-for-aws/releases/latest/download/install.ps1 | iex
```

`moda-skill version`으로 확인합니다. 명령을 찾지 못하면 `~/.local/bin`을 PATH에 추가해 주세요.
오프라인 설치와 미러: [설치 스크립트 상세](docs/REFERENCE.ko.md#설치-스크립트-상세).

### 2. 프로젝트 구성

```bash
mkdir my-assessment && cd my-assessment
moda-skill config --harness kiro      # or claude | codex
moda-skill doctor                     # expect local_prerequisites_ready and mcp: connected
```

`config`는 스킬, AWS Knowledge MCP 서버, 읽기 전용 가드를 이 폴더에 설치합니다. 클라이언트가 가드를 신뢰할지 한 번
묻습니다.

### 3. 실행

먼저 읽기 전용 역할을 만들어 두세요([권한](#권한)). 그다음 프로젝트 폴더에서 클라이언트를 엽니다.

| | Kiro CLI | Claude Code | Codex |
|---|---|---|---|
| 실행 | `kiro-cli chat` | `claude` | `codex` |
| 프로젝트 훅 신뢰 | 워크스페이스를 신뢰할지 물으면 신뢰 | 세션 시작 시 승인 | 폴더를 신뢰한 뒤 `/hooks`에서 `t` |
| 명령별 확인 끄기 | `/tools trust-all` | `--dangerously-skip-permissions` | `-a never -s danger-full-access` |
| 모델과 effort | `/model`에서 모델을 고른 뒤 effort 설정 | `/model`, `/effort high` | `/model` 또는 `-m <model> -c model_reasoning_effort=high` |
| 시작 | `/moda-skill start ...` | `/moda-skill start ...` | `$moda-skill start ...` |

```text
/moda-skill start profile assessment region us-east-1 workload shopnow tag Project=shopnow lang ko
```

에이전트가 계정을 확인하고 메시지 하나로 평가 범위를 확정한 뒤 끝까지 실행합니다. 실행 한 번에 도구 호출이 수백 번
일어나서 위 표처럼 명령별 확인을 끄지만, 가드는 모든 명령과 파일 수정을 계속 검사합니다. 호스트 점검(`ssm`),
Kubernetes(`k8s`), 에이전트 준비도(`ara`) 등 다른 옵션: [시작 옵션](docs/REFERENCE.ko.md#시작-옵션).

## 동작 방식

![평가 한 번의 흐름: 사용자가 시작하면 Kiro CLI, Claude Code 또는 Codex의 메인 에이전트가 다섯 단계 스킬을 따라 헬퍼 스크립트를 실행하고, 헬퍼는 AWS 계정을 읽기 전용으로 읽으며, Specialist SA Agent와 번역 sub-agent가 각자의 부분을 맡고, 훅이 모든 명령을 확인한 뒤 사용자는 assessment.html을 받음](docs/img/ko/how-it-works.svg)

| 단계 | 하는 일 | 스킬 |
|---|---|---|
| 1 · 범위 | 계정과 접근 권한을 확인하고 평가 범위를 함께 확정 | [aws-cli-setup](skills/aws-cli-setup/SKILL.md) |
| 2 · 도구 | AWS Knowledge MCP 서버 연결, 도구 점검 | [aws-mcp-setup](skills/aws-mcp-setup/SKILL.md) |
| 3 · 수집 | 인벤토리, 계정 수준 현황, 컨테이너, 이미지, 소프트웨어 버전 수집 | [aws-as-is-analysis](skills/aws-as-is-analysis/SKILL.md) |
| 4 · 검토 | 6개 영역 등급 산정, 현재 아키텍처 다이어그램 | [aws-architecture-review](skills/aws-architecture-review/SKILL.md) |
| 4a · 에이전트 준비도(선택, `ara`) | AWS Transform 관리형 Agentic Readiness Analysis의 43개 질문으로, 계정과 워크로드 저장소(CodeCommit, 로컬 체크아웃)를 근거로 워크로드가 AI 에이전트의 호출을 받을 준비가 됐는지 판단 | [aws-agentic-readiness](skills/aws-agentic-readiness/SKILL.md) |
| 5 · 현대화 | 다섯 분야 전문가 검토, 방향 판단, 보고서 작성과 번역 | [aws-modernization-pathway](skills/aws-modernization-pathway/SKILL.md) |

[moda-skill](skills/moda-skill/SKILL.template.md)은 단계를 이끄는 `/moda-skill` 진입점이고,
[aws-skills-install](skills/aws-skills-install/SKILL.md)은 해시 검증을 거쳐 스킬을 설치합니다.

### 수집 대상

| 영역 | 대상 |
|---|---|
| AWS 구성 | 태그가 붙은 리소스, CloudFormation 템플릿과 드리프트, Security Hub, GuardDuty, Config, Inspector, Access Analyzer, Compute Optimizer, Trusted Advisor, Health, Organizations, 서비스별 Cost Explorer 비용 |
| 컨테이너 | ECS 태스크 정의와 태스크, ECR 이미지와 스캔 결과, EKS 노드 그룹, 추가 기능, 업그레이드 인사이트, Fargate 프로필 |
| 소프트웨어 | Inspector 결과(CVE, 패키지, 수정 버전), 런타임·프레임워크·AWS SDK 버전과 지원 종료일, 워크로드 저장소의 의존성 매니페스트 |
| 선택 사항(동의한 경우) | SSM Run Command를 통한 호스트 점검(`ssm`), 내보내기 파일로 받은 Kubernetes 워크로드(`k8s`), 에이전트 준비도 분석을 위한 워크로드 CodeCommit 저장소와 로컬 체크아웃의 소스 코드(`ara`) |
| **읽지 않는 것** | S3 객체, 데이터베이스 행, 로그 이벤트, 시크릿 값, 환경 변수 값, Kubernetes Secret과 ConfigMap |

### 판단 기준

Well-Architected 영역마다 정해진 규칙으로 등급을 매기고, 보고서에 그 등급을 결정한 점검 항목을 함께 보여 줍니다.

| 등급 | 규칙(위에서부터 처음 맞는 규칙을 적용) |
|---|---|
| 우선 개선(Fix first) | 심각도 높음인 미충족(FAIL)이 하나라도 있음 |
| 개선 필요(Needs work) | 미충족이 있거나 주의(WARN)가 3건 이상 |
| 주의(Watch) | 주의가 1~2건이거나 확인 질문(UNKNOWN)이 있음 |
| 양호(Sound) | 판정한 점검이 모두 충족이고 확인 질문이 없음 |
| 평가 전(Unassessed) | 판정한 점검이 없음 |

- **다섯 Specialist SA Agent**(컨테이너·서버리스, 데이터베이스, 데이터 분석, 생성형 AI, DevOps)가 각자 분야를
  검토합니다. 제언마다 대상 리소스, 기대 효과, 대안, 되돌리는 방법을 적습니다. "지금은 바꿀 것 없음"도 올바른 결과입니다.
- **일곱 가지 방향과 두 가지 기반 역량**(컨테이너, 서버리스, 관리형 서비스, 관리형 데이터베이스, 관리형 분석, 생성형 AI,
  오픈 소스 / 모던 DevOps, 클라우드 네이티브)을 각각 권고, 조건부 권고, 권고하지 않음, 평가 전으로 판단하고 이유를
  적습니다.
- **숫자에는 출처가 필요합니다.** 보고서의 비용은 AWS Price List의 온디맨드 요금입니다. 없는 근거를 인용하거나, 출처 없이
  금액이나 비율을 적거나, 홍보성 표현을 쓴 제언은 검증기가 거부합니다.

### 모델

중간 수준 이상의 모델을 effort `high` 이상으로 쓰시길 권합니다. 소형 모델은 단계를 건너뛰거나 제언이 얕아지는 경향이
있습니다. `/moda-skill start`가 세션의 모델을 [models.json](skills/moda-skill/assets/models.json) 기준으로 확인하고, 권장
수준보다 낮으면 알려 줍니다.

| 클라이언트 | 권장 모델 |
|---|---|
| Claude Code | Sonnet 이상의 Claude 모델 |
| Codex | 중간 수준 이상의 GPT 모델(mini, nano, luna 제외) |
| Kiro CLI | 위 두 가지 중 하나 |

보고서 번역은 작은 모델을 낮은 effort로 씁니다. Claude Code와 Kiro CLI는 Claude Haiku 5.5, Codex는 세션의 모델을 씁니다.
Amazon Bedrock으로 Claude Code를 쓴다면 계정에서 Claude Haiku 5.5를 활성화해 주세요.
자세한 내용: [보고서 번역](docs/REFERENCE.ko.md#보고서-번역).

## 비용과 소요 시간

![데모 워크로드에서 세 번 실행한 소요 시간과 대략적인 비용: Kiro CLI 41분·약 $3.5, Claude Code 35분·약 $13, Codex 35분·약 $35](docs/img/ko/tested-clients.svg)

| 클라이언트 | 모델 | 소요 시간 | 보고서 | 사용량 | 대략적인 비용(USD) |
|---|---|---|---|---|---|
| Kiro CLI 3.8.1 | `claude-opus-5.5` | 41분 | Final | 173.1 크레딧 | $3.5 |
| Claude Code 2.1.335(Amazon Bedrock) | `claude-opus-5-5` | 35분 | Final | 입력 3,360만(캐시 95%), 출력 62.9만 | $13 |
| Codex CLI 0.172.0(Amazon Bedrock) | `openai.gpt-5.6-sol` | 35분 | Final | 입력 4,540만(캐시 98%), 출력 18.2만 | $35 |

2026-12-04에 데모 워크로드(us-east-1의 스택 7개, 리소스 71개)를 클라이언트마다 한 번씩, 한국어 보고서(번역 포함)와
effort high로 실행한 결과입니다. 보고서를 영어로 받으면 번역을 건너뛰므로 비용이 더 적게 듭니다.

> [!IMPORTANT]
> **비용은 테스트 실행 한 번씩을 바탕으로 한 대략적인 수치이며 확정 금액이 아니고, 가격은 바뀔 수 있습니다.** 이
> 수치로 계획을 세우기 전에 현재 가격을 확인해 주세요.
>
> - **Claude Code, Codex:** 클라이언트 로그의 토큰 수에 AWS Price List(2026-12-03)의 us-east-1 온디맨드 가격을 적용했고,
>   캐시 읽기와 쓰기는 각각의 가격으로 계산했습니다. Claude Code는 글로벌 교차 리전 추론(Global 가격), Codex는 리전
>   엔드포인트(Standard 가격)로 실행했습니다. [Amazon Bedrock 요금](https://aws.amazon.com/bedrock/pricing/)을 참고해 주세요.
> - **Kiro CLI:** [kiro.dev/pricing](https://kiro.dev/pricing/)의 Kiro Pro 플랜 기준인 크레딧 1,000개당 $20로 계산했습니다.
>   추가 크레딧은 개당 $0.04입니다.
> - 세금은 포함하지 않았습니다. 실제 비용은 워크로드, 모델, 리전, 플랜에 따라 달라집니다.

## 보안과 데이터

### 권한

헬퍼 스크립트는 AWS에서 읽기만 합니다. 평가 전용 역할(예: `ModernizationAssessmentRole`)을 하나 만들고 정책 두 개를
연결해 주세요.

| 정책 | 역할 |
|---|---|
| AWS 관리형 **`ReadOnlyAccess`** | 스킬이 하는 모든 호출을 허용합니다. `ViewOnlyAccess`로는 부족합니다(`cloudformation:GetTemplate`, `codecommit:GetFile`이 없음). |
| [`docs/iam/assessment-policy.json`](docs/iam/assessment-policy.json)(인라인) | `ReadOnlyAccess`가 허용하는 데이터 읽기(S3 객체, 시크릿 값, DynamoDB 스캔, 로그 이벤트, Lambda 코드, ECR 레이어, Inspector 코드 스니펫)를 거부합니다. 선택 사항인 호스트 점검을 위해 지정한 인스턴스에 대한 SSM Run Command 하나만 쓰기로 허용합니다. 그 문의 `REGION`, `ACCOUNT_ID`, `INSTANCE_ID`를 바꾸거나 삭제해 주세요. |

- 이 역할을 쓰는 프로필을 `profile <name>`으로 지정해 시작합니다. CloudShell 설정: [docs/CLOUDSHELL.md](docs/CLOUDSHELL.md).
- 호스트 점검에는 대상 인스턴스에 SSM Agent와 `AmazonSSMManagedInstanceCore`도 필요합니다. 이 역할에는 Kubernetes 접근
  권한을 주지 않으며, Kubernetes 객체는 선택 사항인 내보내기 파일로만 들어옵니다.
- 거부된 호출이 있어도 실행은 멈추지 않고, 관련 점검이 UNKNOWN이 되며 보고서에 표시됩니다. 지정한 계정과 다른 계정이면
  실행이 멈춥니다.

### 안전 장치

| 장치 | 하는 일 |
|---|---|
| 읽기 전용 가드 | 모든 `aws` 명령을 실행 전에 검사해, 다른 명령 안에 숨은 AWS 호출까지 포함해 메타데이터 조회가 아닌 호출을 막습니다. `allow-no-guard "<reason>"`을 주지 않으면 가드 없이는 실행이 시작되지 않습니다. |
| 실행의 자격 증명만 사용 | 가드와 헬퍼가 다른 프로필이나 계정을 거부합니다. `moda-skill launch <client> --profile <name>`으로 시작하면 다른 프로필이 에이전트에 보이지도 않습니다. |
| 쓰기 권한 확인 | 프로필에 계정 변경 권한이 있으면 1단계에서 멈춥니다. 마지막에는 `write_audit.py`가 CloudTrail에서 실행 주체가 만든 변경을 나열합니다. |
| 진행 확인 훅(stop gate) | 보고서가 완성될 때까지 에이전트가 작업을 이어가게 합니다. |
| CLI 보안 권고 확인 | 사용하는 AWS CLI 버전에 공개된 보안 권고(예: Windows의 CVE-2026-151629)가 있으면 `moda-skill doctor`와 1단계에서 경고합니다([자세히](docs/SAFETY.ko.md#aws-cli-보안-권고)). |

직접 추가한 AWS 도구(예: AWS API MCP 서버)는 가드가 보지 못합니다. 어떤 경우에도 지켜지는 통제는 읽기 전용 역할입니다.
자세한 내용: [docs/SAFETY.ko.md](docs/SAFETY.ko.md).

### 데이터가 가는 곳

- 수집한 근거는 헬퍼를 실행한 컴퓨터의 `artifacts/`에 저장됩니다([폴더 구성](docs/REFERENCE.ko.md#실행-폴더)).
- 에이전트가 이 근거를 읽으므로 그 내용은 클라이언트의 모델 제공자에게 전달됩니다. 이 계정의 메타데이터를 다뤄도 된다고
  조직에서 승인한 클라이언트를 써 주세요.
- 파일과 보고서에는 계정 ID, ARN 같은 식별자가 들어 있고, 보고서에서는 IAM 사용자 이름만 가려집니다. 둘 다 계정 소유자의
  기밀 정보로 관리하시고, 평가가 끝나면 폴더를 삭제해 주세요.

## 한계

- 등급은 이 툴킷의 자체 규칙([평가 방법](skills/aws-architecture-review/references/review-method.md#qualitative-grades))을
  따릅니다. AWS Well-Architected Tool의 결과나 보안 인증이 아닙니다.
- 헬퍼는 인용한 근거가 실제로 있는지, 숫자에 출처가 있는지 확인하지만 제언이 옳은지까지 증명하지는 못합니다.
- 애플리케이션 로직과 데이터베이스 내용은 검토하지 않습니다. 소스 코드에서는 의존성 매니페스트와 런타임 선언만 읽습니다. 단, `ara`를 주고 소스 읽기에 동의하면 에이전트 준비도 분석이 워크로드 저장소의 소스를 읽습니다([안전 장치](docs/SAFETY.ko.md#에이전트-준비도-분석ara)). 소스가 없으면 질문의 절반가량은 답할 수 없어서 에이전트 준비도 등급은 하한값이 됩니다.
- 취약점은 Amazon Inspector나 ECR 스캔이 다루는 리소스에서만 나오므로, 개수는 최솟값입니다.
- Kubernetes 내보내기(`k8s`)가 없으면 EKS는 AWS API로만 판단합니다.
- 보고서의 비용은 공개 온디맨드 요금이며 청구액 예측이 아닙니다. 절감액, 일정, 공수는 추정하지 않습니다.

## 기여

풀 리퀘스트 전에 실행할 검사는 [CONTRIBUTING.md](CONTRIBUTING.md)에 있습니다. 검증 이력은
[docs/VALIDATION.md](docs/VALIDATION.md)에, 원본 출처와 고정 버전은 [docs/SOURCES.md](docs/SOURCES.md)에 있습니다.

## 보안 문제 신고

[CONTRIBUTING.md](CONTRIBUTING.md#security-issue-notifications)의 절차를 따라 주세요. 취약점은 공개 이슈로 등록하지 말아
주시기 바랍니다.

## 라이선스

MIT-0 라이선스입니다([LICENSE](LICENSE)). 보조 스킬 `aws-diagram-design`과 `aws-bento-deck`은 고정한 커밋 기준으로 각자의
라이선스에 따라 내려받으며, 라이선스는 [dependencies.lock.json](skills/aws-mcp-setup/assets/dependencies.lock.json)에
기록됩니다.
