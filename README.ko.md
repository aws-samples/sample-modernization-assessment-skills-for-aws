# AWS Modernization Assessment Skills

[English](README.md) · **한국어**

**데모 보고서:** [한국어](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-ko.html) · [영어](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-en.html) (데모 워크로드 `shopnow`, 식별자 마스킹)

워크로드 하나를 대상으로 AWS 현대화 평가를 매번 같은 절차로 수행하는 에이전트 스킬입니다. **Kiro CLI, Claude Code,
Codex** 중 하나에 설치하고 에이전트에게 계정과 워크로드를 알려 주면 보고서 한 부를 받습니다. 보고서는 현대화로
시작합니다. 일곱 가지 현대화 방향에서 워크로드가 어디에 있는지와 상위 제언을, 각각 왜 할 만한지와 함께 먼저 보여
줍니다. 이어서 현재 아키텍처, Well-Architected 6개 영역과 등급의 근거가 된 점검 결과, 다섯 Specialist SA Agent의 검토,
종합 목표 아키텍처, 근거를 보여 줍니다.

분석과 보고서 작성은 에이전트가 맡습니다. 매번 같은 결과가 나와야 하는 수집, 점검, 등급 산정, 다이어그램, 렌더링,
검증은 헬퍼 스크립트가 처리합니다.

> **운영 환경용이 아닌 샘플 코드입니다.** 이 저장소는 하나의 접근 방식을 보여 드리기 위한 샘플 코드입니다. 실제 환경에
> 적용하기 전에 보안, 법무, 컴플라이언스 담당 부서와 함께 검토하시고, 평가 권한을 받은 계정에서만 실행하시기 바랍니다.
> 보고서는 AI의 도움을 받아 작성한 초안입니다.

## 보고서 예시

![핵심 요약: 평가 대상, 핵심 문제·미충족 항목·주의 항목·확인 필요 항목 수, 일곱 가지 현대화 방향 한눈에 보기](docs/img/ko/report-at-a-glance.png)

![확인한 구성으로 그린 현재 구성: VPC마다 그림 하나와 리전 서비스 그림 하나를 다이어그램 위 칩으로 골라 보기. 가용 영역과 서브넷별 리소스 배치, 보안 그룹 테두리, 단일 장애 지점 표시](docs/img/ko/report-current-architecture.png)

![Specialist SA Agent의 검토: 지금 보이는 것, 지금은 하지 않을 것과 그 이유, 현재 상태·제안하는 변경·기대 효과가 붙은 제언](docs/img/ko/report-specialist.png)

스크린샷은 데모 워크로드 `shopnow`(CloudFormation 스택 7개, 리소스 71개)를 Claude Code로 평가한
결과입니다. 이 워크로드의 보고서 전체는 브라우저에서 바로 볼 수 있습니다:
[한국어](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-ko.html)(`lang ko`), [영어](https://aws-samples.github.io/sample-modernization-assessment-skills-for-aws/examples/assessment-shopnow-en.html).
같은 파일이 [docs/examples](docs/examples)에도 있습니다. 계정 ID, 사용자와 프로필 이름, 리소스 ID, 로드 밸런서 ID, 조직 ID, 공인
IP 주소, 자동 생성된 이름의 임의 문자열은 예시 값으로 바꿨습니다.

## 빠른 시작

클라이언트별 단계 안내와 화면은 각 가이드에 정리했습니다:
[Kiro CLI](docs/guides/kiro-cli.ko.md) · [Claude Code](docs/guides/claude-code.ko.md) · [Codex](docs/guides/codex.ko.md).
모든 명령과 옵션은 [참조 문서](docs/REFERENCE.ko.md)에 있습니다.

### 1. 설치

Python 3.11 이상(`python3`, Windows에서는 `py -3` 또는 `python`)과 `curl`이 필요합니다.

```bash
# macOS, Linux, WSL or AWS CloudShell
curl -fsSL https://github.com/aws-samples/sample-modernization-assessment-skills-for-aws/releases/latest/download/install.sh | sh
```

```powershell
# Windows, PowerShell 5.1 or 7 (a normal window, not "Run as administrator")
irm https://github.com/aws-samples/sample-modernization-assessment-skills-for-aws/releases/latest/download/install.ps1 | iex
```

설치 스크립트가 안내하면 `~/.local/bin`을 PATH에 추가합니다(`export PATH="$HOME/.local/bin:$PATH"`, 같은 줄을
`~/.zshrc`나 `~/.bashrc`에도 추가). 그다음 `moda-skill version`으로 설치를 확인합니다. 오프라인 설치, 미러, 설치
스크립트가 바꾸는 내용은 [참조 문서](docs/REFERENCE.ko.md#설치-스크립트-상세)에 있습니다.

### 2. 프로젝트 구성

```bash
mkdir my-assessment && cd my-assessment
moda-skill config --harness kiro               # or claude | codex
moda-skill doctor
```

`config`는 단계 스킬과 `/moda-skill` 진입 스킬을 클라이언트의 프로젝트 스킬 폴더에 복사하고, AWS Knowledge MCP 서버를
추가하고, 커밋을 고정한 보조 스킬 두 개를 내려받습니다. Kiro CLI에서는 보고서 번역을 실행하는 소형 모델 에이전트도
설치합니다. 읽기 전용 가드와 진행 확인 훅(stop gate)도 등록합니다([안전 장치](docs/SAFETY.ko.md)). 각
클라이언트는 이 훅을 신뢰할지 한 번 묻고, 가드가 동작할 때만 실행이 시작됩니다. `doctor` 결과에 `local_prerequisites_ready`와 `mcp: connected`가 나와야
합니다.

### 3. 실행

그 폴더에서 클라이언트를 엽니다.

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

평가 한 번에 도구 호출이 수백 번 일어나므로 위 표처럼 명령별 확인을 끕니다. 확인을 꺼도 훅은 모든 셸 명령과 파일
수정을 계속 검사합니다. 에이전트는 계정을 확인하고, 메시지 하나로 평가 범위를 확정하고(이미 알려 준 항목은 다시 묻지
않습니다), 다섯 단계를 실행해 보고서를 작성합니다. 호스트 점검(`ssm`), Kubernetes(`k8s`), `write-ok` 같은 옵션은
[참조 문서](docs/REFERENCE.ko.md#시작-옵션)에 있습니다.

## 보고서 구성

`assessment.html`은 메뉴와 이전/다음 링크가 있는 다섯 페이지짜리 파일 하나입니다.

| 페이지 | 내용 |
|---|---|
| 1 · 핵심 요약 | 평가 범위, 일곱 가지 현대화 방향과 두 가지 기반 역량(각각 상태와 한 줄 이유), 상위 다섯 가지 제언(현재 상태, 변경, 기대 효과), Well-Architected 검토의 주요 개선 사항과 시작할 곳, 보고서 작성 정보(AI 도구, 모델, 모델별 토큰) |
| 2 · AS-IS 아키텍처 | 수집한 구성으로 그린 현재 아키텍처, 수집 범위, 리소스 구성, 소프트웨어와 이미지(런타임, 이미지, 취약점), 내보내기 파일을 준 경우 Kubernetes 워크로드 |
| 3 · Well-Architected 영역 | 영역별 등급과 그 등급을 결정한 점검 항목, 핵심 문제와 제언, 미충족·주의 항목과 확인 질문. 보안은 자체 점검 결과와 가져온 [Service Screener](skills/aws-architecture-review/references/service-screener.md) 결과를 나란히 표시 |
| 4 · 현대화 제언 | 다섯 Specialist SA Agent의 검토(지금 보이는 것, 보류한 선택지와 그 이유, 제언별 기대 효과·정량 근거·선행 조건, 다이어그램), 종합 목표 아키텍처, 아홉 가지 방향별 권고 이유 또는 지금 하지 않는 이유 |
| 부록 | 근거, 평가 방법과 작성 정보, 전체 점검 결과, 계정 수준 서비스, 참고 자료, 용어 |

보고서는 영어로 작성됩니다. `lang ko`(또는 다른 언어 태그)를 주면 완성된 보고서를 마지막에 한 번 번역해
`06-assessment-ko/`에 만들고, 영어 보고서는 그 옆에 그대로 남습니다.

실행 한 번에 만들어지는 모든 파일은 폴더 하나에 남습니다.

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
  05-modernization/    specialist reviews and diagrams, pathways, target diagram
  06-assessment/       assessment.html and assessment.md (English)
  06-assessment-ko/    the translated report, with lang ko
  localization-work/   translation plan and checks
```

## 평가가 살펴보는 대상

- **워크로드의 AWS 구성.** 태그가 붙은 모든 서비스(Resource Groups Tagging API), 기본 서비스와 새로 발견한 서비스의
  인벤토리, CloudFormation 템플릿과 스택 드리프트, 그리고 계정 수준 현황을 봅니다. 계정 수준 현황에는 Security Hub,
  GuardDuty, Config, Inspector, Access Analyzer, Compute Optimizer, Trusted Advisor, Health, Organizations, 서비스별
  Cost Explorer 비용이 들어갑니다.
- **컨테이너와 이미지.** ECS 태스크 정의와 태스크(이미지, CPU와 메모리, 상태 확인, 실행 사용자와 권한, 참조로 전달하는
  시크릿), ECR 이미지와 스캔 결과, EKS 노드 그룹, 추가 기능과 호환되는 최신 버전, 업그레이드 인사이트, Fargate 프로필을
  봅니다.
- **소프트웨어.** 워크로드가 실행하는 인스턴스, 함수, 이미지의 Amazon Inspector 결과(CVE, 패키지, 설치된 버전과 수정
  버전), 런타임과 프레임워크와 AWS SDK의 버전과 지원 종료일, 워크로드 저장소의 의존성 매니페스트와 버전을 봅니다.
- **선택 사항(동의한 경우에만).** SSM Run Command를 통한 호스트 점검(`ssm <instance-id>`)과 Kubernetes 워크로드(`k8s`)를
  봅니다. Kubernetes 워크로드에서는 레플리카, 요청과 제한, 프로브, HPA와 PDB, 보안 컨텍스트, 이미지를 확인합니다.
  [안전 장치](docs/SAFETY.ko.md#kubernetes-점검)를 참고해 주세요.

데이터 내용은 읽지 않습니다. S3 객체, 데이터베이스 행, 로그 이벤트, 시크릿 값, 환경 변수 값, Kubernetes Secret과
ConfigMap이 모두 여기에 해당합니다.

## 판단 방식

- **점검 결과마다 근거를 가리킵니다.** 점검 결과에는 리소스와 원본 근거 파일이 적히고, 그 근거가 API로 읽은 구성인지,
  템플릿이나 소스 코드의 선언인지, 스캔 결과인지, 호스트에서 측정한 값인지 표시됩니다. 판단할 수 없는 항목은 추정하지
  않고 "확인 필요"로 보고합니다.
- **등급에는 이유가 붙습니다.** 영역마다 공개된 규칙으로 등급을 매기고, 등급 타일마다 그 등급을 결정한 점검 항목을 보여
  줍니다. 숫자 점수는 부록에만 나옵니다.

  | 등급 | 규칙(위에서부터 처음 맞는 규칙을 적용) |
  |---|---|
  | 우선 개선(Fix first) | 심각도 높음인 미충족(FAIL)이 하나라도 있음 |
  | 개선 필요(Needs work) | 미충족이 있거나 주의(WARN)가 3건 이상 |
  | 주의(Watch) | 주의가 1~2건이거나 확인 질문(UNKNOWN)이 있음 |
  | 양호(Sound) | 판정한 점검이 모두 충족이고 확인 질문이 없음 |
  | 평가 전(Unassessed) | 판정한 점검이 없음 |

- **다섯 Specialist SA Agent.** 컨테이너·서버리스, 데이터베이스, 데이터 분석, 생성형 AI, DevOps 분야를 맡습니다. 각각
  AWS 스페셜리스트 SA 역할을 맡은 AI 에이전트로, 자기 분야를 검토하고 제안하는 변경을 다이어그램으로 그립니다. 제언마다
  대상 리소스, 기대 효과, 대안(현재 구성을 개선하는 방법도 대안에 포함), 되돌리는 방법, 근거를 적습니다. 보류한
  선택지마다 지금 하지 않는 이유와 다시 검토할 조건을 적습니다. "지금은 바꿀 것 없음"도 올바른 검토 결과입니다.
- **일곱 가지 현대화 방향과 두 가지 기반 역량.** 컨테이너, 서버리스, 관리형 서비스, 관리형 데이터베이스, 관리형 분석,
  생성형 AI, 오픈 소스의 일곱 방향과 모던 DevOps, 클라우드 네이티브의 두 기반 역량을 각각 권고, 조건부 권고, 권고하지
  않음, 평가 전 중 하나로 판단하고, 같은 표에 이유를 적습니다.
- **숫자에는 출처가 있습니다.** 비용은 AWS Price List API의 온디맨드 요금을 산정 기준과 함께 보여 주며, 청구액 예측이
  아닙니다. 존재하지 않는 근거를 인용하거나, 출처 없이 금액, 일정, 개선 비율을 적거나, 홍보성 표현을 쓴 제언은 검증기가
  거부합니다. AWS Transform이나 Amazon Inspector 같은 서비스는 점검 결과가 필요로 할 때만 제안합니다(오래된 런타임,
  취약한 패키지, 어떤 스캔도 다루지 않는 리소스).

## 동작 방식

![평가 한 번의 흐름: 사용자가 시작하면 Kiro CLI, Claude Code 또는 Codex의 메인 에이전트가 다섯 단계 스킬을 따라 헬퍼 스크립트를 실행하고, 헬퍼는 AWS 계정을 읽기 전용으로 읽으며, Specialist SA Agent와 번역 sub-agent가 각자의 부분을 맡고, 훅이 모든 명령을 확인한 뒤 사용자는 assessment.html을 받음](docs/img/ko/how-it-works.svg)

| 단계 | 스킬 | 결과물 |
|---|---|---|
| 0 | [moda-skill](skills/moda-skill/SKILL.template.md), [aws-skills-install](skills/aws-skills-install/SKILL.md) | `/moda-skill` 진입점, 해시 검증을 거친 설치, MCP 설정 |
| 1 | [aws-cli-setup](skills/aws-cli-setup/SKILL.md) | 확인한 계정과 접근 권한, 확정한 평가 범위 |
| 2 | [aws-mcp-setup](skills/aws-mcp-setup/SKILL.md) | AWS Knowledge MCP, 보조 스킬, 도구 점검, 실행 메타데이터 |
| 3 | [aws-as-is-analysis](skills/aws-as-is-analysis/SKILL.md) | 인벤토리, 계정 수준 현황, 원본 근거, 컨테이너와 이미지와 소프트웨어 정보, 선택 사항인 호스트 점검과 Kubernetes 점검 |
| 4 | [aws-architecture-review](skills/aws-architecture-review/SKILL.md) | 6개 영역의 점검 결과와 등급, 현재 구성 다이어그램 |
| 5 | [aws-modernization-pathway](skills/aws-modernization-pathway/SKILL.md) | Specialist SA Agent 검토, 현대화 방향, 목표 다이어그램, 보고서와 번역본 |

각 스킬은 에이전트가 따르는 `SKILL.md`, `scripts/` 아래의 헬퍼 스크립트, `references/` 아래의 참고 문서로 이루어져
있습니다. 단계마다 계정과 실행 ID가 앞 단계와 같은지 확인합니다. 아키텍처 다이어그램은 수집한 구성을 바탕으로
코드(`diagram.py`)가 보조 스킬 `aws-diagram-design`의 공식 AWS 아이콘으로 그립니다. 모델이 그리지 않습니다. 보조 스킬
`aws-diagram-design`과 `aws-bento-deck`은 [고정한 커밋](skills/aws-mcp-setup/assets/dependencies.lock.json) 기준으로
라이선스와 함께 내려받습니다.

### 모델

중간 수준 이상의 모델을 effort `high` 이상으로 쓰시길 권합니다. 권장 사항이며, 이 조건 때문에 평가가 멈추지는 않습니다.

| 클라이언트 | 권장 | 테스트한 모델 |
|---|---|---|
| Claude Code | Sonnet 이상의 Claude 모델 | `claude-opus-5-5` |
| Codex | 중간 수준 이상의 GPT 모델(mini, nano, luna 제외) | `openai.gpt-6-astra` |
| Kiro CLI | 위 두 가지 중 하나 | `claude-opus-5.5` |

소형 모델은 단계를 건너뛰거나 제언이 얕아지는 경향이 있습니다. `/moda-skill start`는 클라이언트의 세션 기록에서 모델과
effort를 읽어 권장 사항을 한 줄로 알려 줍니다. 보고서에는 사용한 모델이 기록되고, 소형 모델을 쓴 경우 그 사실이
표시됩니다. 모델 등급은 [models.json](skills/moda-skill/assets/models.json)에 정의되어 있습니다.

보고서 번역은 일부러 낮은 effort로, 작은 모델에서 실행합니다. Claude Code와 Kiro CLI는 Claude Haiku 5.5를 씁니다
(Claude Code는 `moda-skill config`가 프로젝트 설정에서 `haiku`를 이 모델로 지정하고, Kiro CLI는 `moda-translator` 에이전트를 씁니다).
Codex는 세션의 모델을 낮은 effort로, 부모 대화 없이 시작합니다. Codex는 하위 에이전트에 작업을 부모 모델만 읽을 수 있는 형태로 넘기기 때문입니다. 번역에는 깊은 추론보다 숫자와 용어를 정확히
지키는 일이 중요합니다. 번역 검사기는 숫자나 식별자가 바뀐 번역, 피해야 할 용어, 영어로 남은 라벨, 서술형 문장 끝,
그리고 여전히 영어처럼 읽히는 문장을 거부합니다. 마지막 항목은 단어 단위 치환의 흔적으로, 측정한 Codex 실행에서 Luna가
이런 결과를 냈습니다. 지정한 모델을 쓸 수 없으면 에이전트가 한 단계 큰 모델로 다시 시도합니다. Amazon Bedrock으로 Claude Code를 쓴다면 계정에서 Claude Haiku 5.5가 활성화되어 있는지 확인해 주세요.

## 권한

헬퍼 스크립트는 AWS에서 읽기만 하므로, 모든 리소스를 읽을 수 있는 역할 하나면 충분합니다. 평가 전용 역할(예: 자기
계정을 신뢰하는 `ModernizationAssessmentRole`)을 만들고 다음 두 정책을 연결해 주세요.

1. AWS 관리형 정책 **`ReadOnlyAccess`**("AWS managed - job function" 유형). `inspector2:ListFindings`와 EKS 인사이트,
   추가 기능 조회를 포함해 스킬이 하는 모든 호출을 허용합니다. `ViewOnlyAccess`로는 부족합니다.
   `cloudformation:GetTemplate`과 `codecommit:GetFile`이 없기 때문입니다.
2. 인라인 정책 [`docs/iam/assessment-policy.json`](docs/iam/assessment-policy.json). `ReadOnlyAccess`만으로는 허용되는
   데이터와 내용 읽기(`s3:GetObject`, `secretsmanager:GetSecretValue`, `dynamodb:Scan`, `logs:GetLogEvents`,
   `lambda:GetFunction`, Inspector 코드 스니펫, ECR 레이어 다운로드)를 거부합니다. 스킬이 할 수 있는 유일한 쓰기 작업인
   SSM Run Command도 허용합니다. 선택 사항인 호스트 점검(그리고 호스트를 거친 Kubernetes 내보내기)에 쓰며, 대상은
   `AWS-RunShellScript` 문서와 지정한 인스턴스로 한정됩니다. 평가할 때마다
   `HostInspectionRunShellScriptOnNamedInstances` 문의 `REGION`, `ACCOUNT_ID`, `INSTANCE_ID`를 바꾸고, 호스트 점검을
   하지 않는다면 이 문을 삭제해 주세요.

CloudShell에서는 이 역할을 쓰는 프로필을 만듭니다. 원본 자격 증명은 컨테이너 자격 증명 공급자가 제공하고 갱신하므로
디스크에 키가 저장되지 않습니다.

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
aws configure set role_arn arn:aws:iam::$ACCOUNT:role/ModernizationAssessmentRole --profile assessment
aws configure set credential_source EcsContainer --profile assessment
aws configure set region us-east-1 --profile assessment
aws --profile assessment sts get-caller-identity     # Arn ends in assumed-role/ModernizationAssessmentRole/...
```

그다음 에이전트에게 `profile assessment`를 쓰라고 알려 주시면 됩니다. 호스트 점검을 하려면 점검할 인스턴스에 SSM Agent와
`AmazonSSMManagedInstanceCore` 정책이 연결된 인스턴스 프로파일도 있어야 합니다. 툴킷은 이 역할에 Kubernetes 접근 권한을
주지 않습니다(EKS 액세스 항목을 만들지 않고 토큰도 발급하지 않습니다). Kubernetes 객체는 선택 사항인 내보내기로만
들어옵니다([자세히](docs/SAFETY.ko.md#kubernetes-점검)).

거부된 호출이 있어도 평가는 멈추지 않습니다. 수집기는 `access_denied`로 기록하고, 관련 점검은 UNKNOWN이 되며, 보고서에
그 사실이 표시됩니다. 계정이 다르면 평가가 멈춥니다. STS가 돌려준 계정이 지정한 계정과 다르면 실행이 끝납니다.

**수집한 데이터가 가는 곳.** 모든 결과는 헬퍼를 실행한 컴퓨터의 `artifacts/` 아래에 저장됩니다. 에이전트가 이 근거를
읽고 보고서를 작성하므로, 그 내용은 사용하는 에이전트의 모델 제공자에게 전달됩니다. 이 계정의 메타데이터를 다뤄도
된다고 조직에서 승인한 에이전트를 사용해 주세요. 파일에는 식별자(계정 ID, ARN, IAM 사용자 이름)가 가려지지 않은 채로
들어 있고, 의존성 이름과 버전, `k8s`를 지정한 경우 민감한 필드를 지운 Kubernetes 객체도 들어 있습니다. 보고서에는 계정
ID와 리소스 ARN이 그대로 나오고, IAM 사용자 이름만 가려집니다. 폴더와 보고서 모두 계정 소유자의 기밀 정보로 관리하시고,
평가 업무가 끝나면 폴더를 삭제해 주세요.

## 안전 장치

- **읽기 전용 가드와 진행 확인 훅.** 가드가 모든 `aws` 명령을 실행 전에 검사해 메타데이터 조회가
  아닌 호출을 막습니다. 데이터와 자격 증명 읽기, 다른 명령 안에 숨은 AWS 호출, 에이전트가 실행하는 `kubectl`도 막습니다.
  실행에 범위가 정해지면 모든 AWS 호출은 그 실행의 프로필을 써야 하고, 에이전트가 직접 작성한 명령은 먼저
  `plan_check.py`의 승인을 받아야 합니다. 진행 확인 훅은 보고서가 완성될 때까지 에이전트가 작업을 이어가게 합니다.
  가드가 동작하지 않으면 `allow-no-guard "<reason>"`을 주지 않는 한 실행을 시작하지 않습니다.
- **실행의 AWS 자격 증명만 사용.** 가드와 헬퍼는 다른 프로필이나 계정을 거부합니다. `moda-skill launch <client>
  --profile <name>`(또는 `--environment`)으로 시작하면 이 컴퓨터의 다른 프로필이 에이전트의 명령에 아예 보이지
  않습니다([자세히](docs/SAFETY.ko.md#실행의-자격-증명만-보이게-클라이언트-시작하기)).
- **계정을 변경할 수 있는 프로필.** 1단계에서 IAM 정책 시뮬레이터로 프로필을 확인하고, 변경 권한이 있으면 멈춥니다.
  읽기 전용 프로필로 바꾸기, 중단하기, 이유를 적고 계속하기 중 하나를 고릅니다(이유는 `write-ok "<reason>"`으로 미리 줄
  수도 있습니다). 마지막에는 `write_audit.py`가 CloudTrail에서 실행 주체가 만든 변경을 모두 나열합니다.

직접 추가한 AWS 도구(예: AWS API MCP 서버)는 가드가 보지 못합니다. 어떤 경우에도 지켜지는 통제는 읽기 전용 역할입니다.
자세한 내용은 [docs/SAFETY.ko.md](docs/SAFETY.ko.md)에 있습니다.

## 테스트한 클라이언트

2026-12-04에 클라이언트마다 us-east-1의 두 워크로드에서 평가를 한국어 보고서(`lang ko`, 번역 포함)와 effort high로
한 번씩 끝까지 실행했습니다. 하나는 샘플 보고서의 데모 워크로드(CloudFormation 스택 7개, 리소스 71개)이고, 다른 하나는
워크숍 계정에 있는 Amazon EC2 기반 레거시 애플리케이션입니다.

![여섯 번 실행의 소요 시간과 대략적인 비용: 데모 워크로드에서 Kiro CLI 41분·약 $3.5, Claude Code 35분·약 $13, Codex 35분·약 $35, 레거시 EC2 워크로드에서 Kiro CLI 36분·약 $2.8, Claude Code 35분·약 $12, Codex 30분·약 $21](docs/img/ko/tested-clients.svg)

| 워크로드 | 클라이언트 | 모델 | 소요 시간 | 보고서 | 사용량 | 대략적인 비용(USD) |
|---|---|---|---|---|---|---|
| 데모 | Kiro CLI 3.8.1 | `claude-opus-5.5`, 번역 `claude-haiku-5.5` | 41분 | Final | 173.1 크레딧 | $3.5 |
| 데모 | Claude Code 2.1.335(Amazon Bedrock) | `claude-opus-5-5`, 번역 `claude-haiku-5-5` | 35분 | Final | 입력 3,360만(캐시 95%), 출력 62.9만 | $13 |
| 데모 | Codex CLI 0.172.0(Amazon Bedrock) | `openai.gpt-5.6-sol`, 번역 `openai.gpt-5.6-luna` | 35분 | Final | 입력 4,540만(캐시 98%), 출력 18.2만 | $35 |
| 레거시 EC2 | Kiro CLI 3.8.1 | `claude-opus-5.5`, 번역 `claude-haiku-5.5` | 36분 | Final | 138.5 크레딧 | $2.8 |
| 레거시 EC2 | Claude Code 2.1.335(Amazon Bedrock) | `claude-opus-5-5`, 번역 `claude-haiku-5-5` | 35분 | Final | 입력 2,760만(캐시 95%), 출력 44.3만 | $12 |
| 레거시 EC2 | Codex CLI 0.172.0(Amazon Bedrock) | `openai.gpt-5.6-sol`, 번역 `openai.gpt-5.6-sol` | 30분 | Final | 입력 2,220만(캐시 97%), 출력 13.0만 | $21 |

소요 시간은 시작 메시지부터 마지막 메시지까지입니다. 보고서를 영어로 받는 실행은 번역을 건너뛰므로 시간과 비용이 덜
듭니다. 수치는 각각 한 번 실행한 결과이며 벤치마크가 아닙니다.

**비용은 이 테스트 실행을 바탕으로 계산한 대략적인 수치이며 확정 금액이 아니고, 가격은 바뀔 수 있습니다.** 클라이언트
로그의 토큰 수에 2026-12-03 AWS Price List의 us-east-1 온디맨드 가격([Amazon Bedrock 요금](https://aws.amazon.com/bedrock/pricing/)
참고)을 적용했고, 프롬프트 캐시 읽기와 쓰기는 각각의 가격으로 계산했습니다. Claude Code는 글로벌 교차 리전 추론
프로필(Global 가격), Codex는 리전 엔드포인트(Standard 가격)로 실행했습니다. Kiro CLI는
[kiro.dev/pricing](https://kiro.dev/pricing/)의 Kiro Pro 플랜 기준인 크레딧 1,000개당 $20로 계산했으며, 추가 크레딧은
개당 $0.04로 두 배입니다. 세금은 포함하지 않았습니다. 실제 비용은 워크로드, 모델, 리전, 플랜과 실행 시점의 가격에 따라
달라지므로 이 수치로 계획을 세우기 전에 현재 가격을 확인하세요. 데모 실행에서 Codex는 `openai.gpt-5.6-luna`로
번역했고, 지금은 레거시 EC2 실행처럼 세션의 모델로 번역합니다.

## 한계

- 등급, 점수, 현대화 방향 판단은 [평가 방법](skills/aws-architecture-review/references/review-method.md#qualitative-grades)에
  정리된 이 툴킷의 자체 규칙을 따르며, 항상 같은 방식으로 산출됩니다. AWS Well-Architected Tool의 결과나 보안 인증이
  아닙니다.
- 핵심 문제와 Specialist SA Agent 제언은 에이전트가 작성합니다. 헬퍼는 인용한 근거가 실제로 있는지 확인하고 지어낸 금액,
  일정, 홍보성 표현을 거부하지만, 제언이 옳은지까지 증명하지는 못합니다.
- 평가 범위는 지정한 워크로드입니다. 애플리케이션 로직은 검토하지 않습니다. 소스 코드에서는 의존성 매니페스트와 런타임
  선언만 읽습니다. 데이터베이스 내용도 확인하지 않습니다.
- 취약점은 Amazon Inspector(또는 ECR 기본 스캔)가 스캔하는 리소스에서만 나옵니다. 리소스별 목록에는 상한이 있어서
  개수는 최솟값입니다. 지원 종료일은 확인 날짜와 출처를 함께 적은 자체 관리 표에서 가져옵니다.
- Kubernetes 내부는 내보내기(`k8s`)가 있을 때만 봅니다. 내보내기가 없으면 EKS는 AWS API로 판단합니다.
- 비용은 산정 기준을 함께 적은 공개 온디맨드 요금이며, 청구액 예측이 아닙니다. 절감액, 일정, 인일 단위 공수는 추정하지
  않습니다.
- AI 도구, 모델, 사용량은 에이전트가 적는 값이 아니라 클라이언트의 세션 기록에서 읽은 값입니다. Claude Code와 Codex는
  모델별 토큰을 기록합니다. Kiro CLI는 세션의 크레딧을 기록하며, 하위 에이전트가 어떤 모델을 썼는지는 기록하지 않습니다.
  클라이언트는 턴이 끝날 때 그 턴의 사용량을 기록하므로, 훅이 없으면 마지막 턴은 `report`를 다시 실행해야 반영됩니다.

## 검증

```bash
python3 -m unittest discover -s tests                                 # unit tests (no AWS access)
python3 scripts/validate_bundle.py                                    # SKILL.md front matter, references, assets
python3 skills/aws-skills-install/scripts/build_manifest.py --check   # install manifest matches sources
```

`report_kit.py`의 두 사본은 바이트 단위까지 같아야 하며, 테스트에서 이를 확인합니다. 검증 이력은
[docs/VALIDATION.md](docs/VALIDATION.md)에, 원본 출처와 고정 버전은 [docs/SOURCES.md](docs/SOURCES.md)에 있습니다.

## 기여

[CONTRIBUTING.md](CONTRIBUTING.md)를 참고해 주세요. `skills/` 아래를 수정했다면 매니페스트를 다시
생성하고(`python3 skills/aws-skills-install/scripts/build_manifest.py`) 위의 세 가지 검증을 실행해 주세요. 스킬 정의와
기준이 되는 보고서 초안은 영어로 작성합니다. 다른 언어의 보고서는 `localize_artifacts.py`와 용어집으로 만들며, 스킬 문서
자체는 번역하지 않습니다.

## 보안

보안 문제를 발견하셨다면 [CONTRIBUTING.md](CONTRIBUTING.md#security-issue-notifications)의 절차에 따라 알려 주세요.
취약점은 공개 이슈로 등록하지 말아 주시기 바랍니다.

## 라이선스

이 프로젝트는 MIT-0 라이선스를 따릅니다. 자세한 내용은 [LICENSE](LICENSE)를 참고해 주세요. 보조 스킬은 고정한 커밋
기준으로 각자의 라이선스에 따라 내려받습니다. 해당 라이선스는
[dependencies.lock.json](skills/aws-mcp-setup/assets/dependencies.lock.json)에 기록되고, 설치된 보조 스킬 옆에
`UPSTREAM-LICENSE`로 복사됩니다.
