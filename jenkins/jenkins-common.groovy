/**
 * Shared helpers for UBR Jenkins pipelines (GUI, Regression, Throughput).
 * Load in each Jenkinsfile: def senao = load 'jenkins/jenkins-common.groovy'
 */

def resolveUserEmail() {
    def buildCauses = currentBuild.getBuildCauses()
    def userCause = buildCauses.find { it._class == 'hudson.model.Cause$UserIdCause' }
    def buildUserId = userCause?.userId ?: 'unknown'
    def userEmails = [
        'puneet': 'puneet.sharma@senao.com',
        'harman': 'harmanjot.singh@senao.com',
        'mahesh': 'mahesh.battala@senao.com',
        'sandeep': 'sandeep.manchikanti@senao.com',
        'sampath': 'sampath.marella@senao.com',
        'jayanth': 'jayanth.munnaluru@senao.com',
        'srilatha': 'srilatha.tadiboina@senao.com',
        'phani': 'phani.darla@senao.com',
        'dinesh': 'dinesh.redddy@senao.com'
    ]
    return [
        name: userCause?.userName ?: 'Unknown User',
        id: buildUserId,
        email: userEmails.get(buildUserId, 'harmanjot.singh@senao.com')
    ]
}

def standardReportBasename(String prefix) {
    def dateStr = new Date().format('yyyyMMdd')
    return "${prefix}_${env.BUILD_ID}_Report_${dateStr}"
}

def copyRegressionReport(String destFile) {
    sh """
        set -e
        src='reports/artifacts/Regression_Report.html'
        if [ ! -f "\$src" ]; then
          latest=\$(ls -t reports/artifacts/Regression_Report_*.html 2>/dev/null | head -1 || true)
          if [ -z "\$latest" ]; then
            echo "No reports/artifacts/Regression_Report.html (or legacy timestamped copy) found"
            exit 1
          fi
          src="\$latest"
        fi
        cp "\$src" "${destFile}"
        echo "Copied \$src -> ${destFile}"
    """
}

def copyLatestPerformanceReport(String destFile) {
    // Prefer Grafana-style HTML (default throughput report). Classic Performance_Report_*.html is fallback.
    sh """
        set -e
        latest=\$(ls -t reports/artifacts/Performance_Report_*_Grafana.html 2>/dev/null | head -1 || true)
        if [ -z "\$latest" ]; then
          latest=\$(ls -t reports/artifacts/Performance_Report_*.html 2>/dev/null | grep -v '_Grafana\\.html\$' | head -1 || true)
        fi
        if [ -z "\$latest" ]; then
          echo "No reports/artifacts/Performance_Report_*_Grafana.html (or classic) found"
          exit 1
        fi
        cp "\$latest" "${destFile}"
        echo "Copied \$latest -> ${destFile}"
    """
}

def copyLatestCpuReport(String destFile) {
    sh """
        set -e
        latest=\$(ls -t reports/artifacts/CPU_Report_*_Grafana.html 2>/dev/null | head -1 || true)
        if [ -z "\$latest" ]; then
          echo "No reports/artifacts/CPU_Report_*_Grafana.html found"
          exit 1
        fi
        cp "\$latest" "${destFile}"
        csv="\${latest%_Grafana.html}.csv"
        if [ -f "\$csv" ]; then
          cp "\$csv" "${destFile.replace('.html', '.csv')}"
          echo "Copied \$csv -> ${destFile.replace('.html', '.csv')}"
        fi
        echo "Copied \$latest -> ${destFile}"
    """
}

def copyLatestChannelConnectivityReport(String destFile) {
    sh """
        set -e
        latest=\$(ls -t reports/artifacts/Channel_Connectivity_*_Grafana.html 2>/dev/null | head -1 || true)
        if [ -z "\$latest" ]; then
          echo "No reports/artifacts/Channel_Connectivity_*_Grafana.html found"
          exit 1
        fi
        cp "\$latest" "${destFile}"
        echo "Copied \$latest -> ${destFile}"
    """
}

def copyLatestSpectrumReport(String destFile) {
    sh """
        set -e
        latest=\$(ls -t reports/artifacts/Spectrum_Campaign_*_Grafana.html 2>/dev/null | head -1 || true)
        if [ -z "\$latest" ]; then
          echo "No reports/artifacts/Spectrum_Campaign_*_Grafana.html found"
          exit 1
        fi
        cp "\$latest" "${destFile}"
        echo "Copied \$latest -> ${destFile}"
    """
}

def copyLatestDdrsReport(String destFile) {
    sh """
        set -e
        latest=\$(ls -t reports/artifacts/DDRS_Campaign_*_Grafana.html 2>/dev/null | head -1 || true)
        if [ -z "\$latest" ]; then
          echo "No reports/artifacts/DDRS_Campaign_*_Grafana.html found"
          exit 1
        fi
        cp "\$latest" "${destFile}"
        echo "Copied \$latest -> ${destFile}"
    """
}

def publishSenaoHtmlReport(String reportFile, String reportLabel) {
    if (!reportFile || !fileExists(reportFile)) {
        echo "HTML report not found for publishHTML: ${reportFile}"
        return false
    }
    def parts = reportFile.tokenize('/')
    def reportName = parts[-1]
    def reportDir = parts.size() > 1 ? parts[0..-2].join('/') : '.'
    publishHTML(target: [
        allowMissing: false,
        alwaysLinkToLastBuild: true,
        keepAll: true,
        reportDir: reportDir,
        reportFiles: reportName,
        reportName: reportLabel
    ])
    return true
}

def sendSenaoPipelineEmail(Map cfg) {
    def user = resolveUserEmail()
    def mailDate = new Date().format('dd MMM yyyy, HH:mm:ss z', TimeZone.getTimeZone('Asia/Kolkata'))
    def resultColor = currentBuild.currentResult == 'SUCCESS' ? 'green' : 'orange'
    def reportFile = cfg.reportFile ?: ''
    def hasReport = reportFile && fileExists(reportFile)
    def csvFile = cfg.csvFile ?: ''
    def hasCsv = csvFile && fileExists(csvFile)

    def reportSection = hasReport
        ? """<p><strong>HTML report:</strong>
            <a href="${env.BUILD_URL}artifact/${reportFile}">Download report</a>
            &nbsp;|&nbsp;
            <a href="${env.BUILD_URL}">Open build in Jenkins</a></p>"""
        : """<p><strong>HTML report:</strong> not generated.
            See the <a href="${env.BUILD_URL}console">build console</a>.</p>"""

    def attachments = []
    if (hasReport) {
        attachments << reportFile
    }
    if (hasCsv) {
        attachments << csvFile
    }

    def mailParams = [
        subject: "${cfg.subjectPrefix} — ${currentBuild.fullDisplayName} — ${currentBuild.currentResult}",
        body: """\
            <html><body style="font-family:Segoe UI,sans-serif;color:#334155;">
                <h2 style="color:#1e3a8a;">${cfg.reportTitle}</h2>
                <p><strong>Build:</strong> ${currentBuild.fullDisplayName}</p>
                <p><strong>Status:</strong> <span style="color:${resultColor};">${currentBuild.currentResult}</span></p>
                <p><strong>Started by:</strong> ${user.name} (${user.id})</p>
                <p><strong>Time:</strong> ${mailDate}</p>
                <p><strong>Target stand:</strong> ${TARGET_STAND}</p>
                <hr/>
                ${cfg.detailsHtml ?: ''}
                ${reportSection}
                <p style="color:#64748b;font-size:12px;">Senao UBR Automation — ${cfg.footerNote}</p>
            </body></html>
        """,
        to: user.email,
        mimeType: 'text/html'
    ]
    if (!attachments.isEmpty()) {
        mailParams.attachmentsPattern = attachments.join(',')
    }
    try {
        emailext(mailParams)
    } finally {
        sendSenaoPipelineTelegram(cfg)
    }
}

def cpuPlanText(String caseIds, String duration) {
    def names = [
        '1': 'no link, webpage closed',
        '2': 'link up, webpage closed',
        '3': 'no link, webpage open',
        '4': 'link up, webpage open',
        '5': 'webpage open, throughput',
        '6': 'webpage closed, throughput',
    ]
    def words = []
    for (id in (caseIds ?: '').split(',')) {
        def key = id.trim()
        if (key) {
            words << (names[key] ?: key)
        }
    }
    def shown = words ? words.join(', then ') : 'no cases'
    return duration ? "${shown} · ${duration} each" : shown
}

def telegramHtml(String value) {
    return (value ?: '')
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
}

def telegramSpan(int seconds) {
    def total = Math.max(seconds, 0)
    def hours = (int) (total / 3600)
    def mins = (int) ((total % 3600) / 60)
    if (hours > 0 && mins > 0) {
        return "${hours} h ${mins} min"
    }
    if (hours > 0) {
        return "${hours} h"
    }
    if (total >= 60) {
        return "${mins} min"
    }
    return "${total} s"
}

def telegramClock(Date when) {
    return when.format('HH:mm', TimeZone.getTimeZone('Asia/Kolkata')) + ' IST'
}

def telegramMark(String result) {
    def value = (result ?: '').toUpperCase()
    if (value == 'SUCCESS') {
        return '✅'
    }
    if (value == 'FAILURE' || value == 'UNSTABLE' || value == 'ABORTED') {
        return '❌'
    }
    return '▶️'
}

def telegramLink() {
    def buildUrl = env.BUILD_URL ?: ''
    return buildUrl ? "<a href=\"${telegramHtml(buildUrl)}\">Open build</a>" : ''
}

def telegramDescription(Map updates) {
    def keys = ['expected_s', 'tg_msg', 'fw']
    def values = [:]
    for (token in (currentBuild.description ?: '').tokenize(' ')) {
        def parts = token.split('=', 2)
        if (parts.size() == 2 && keys.contains(parts[0])) {
            values[parts[0]] = parts[1]
        }
    }
    updates.each { key, value ->
        if (value) {
            values[key.toString()] = value.toString()
        }
    }
    def tokens = []
    for (key in keys) {
        if (values[key]) {
            tokens << "${key}=${values[key]}"
        }
    }
    currentBuild.description = tokens.join(' ')
}

def telegramMessageId() {
    def matcher = (currentBuild.description ?: '') =~ /tg_msg=(\d+)/
    return matcher ? matcher[0][1] : ''
}

def telegramFailureLine() {
    def result = currentBuild.currentResult ?: 'SUCCESS'
    if (result == 'SUCCESS') {
        return ''
    }
    try {
        def lines = currentBuild.rawBuild.getLog(200)
        for (int index = lines.size() - 1; index >= 0; index--) {
            def text = lines[index].toString()
            if (text.contains('ERROR:') || text.contains('FAIL:')) {
                return text.replaceAll(/\u001B\[[0-9;]*m/, '').take(240).trim()
            }
        }
    } catch (Exception ignored) {
        return ''
    }
    return ''
}

def telegramFirmware(String reportFile) {
    if (!reportFile || !fileExists(reportFile)) {
        return ''
    }
    def matcher = readFile(reportFile) =~ /BTS FW ([^<]+)/
    return matcher ? matcher[0][1].trim() : ''
}

// Report chats are telegram-chat-ids. A starter who has sent /link is added
// from telegram-user-chats. The group card is one message, edited when the build ends.
def telegramDeliver(String text, String reportFile, boolean toReport, boolean toGroup, boolean keyboard, String editId) {
    writeFile file: '.telegram-status.txt', text: text
    withEnv([
        "TG_REPORT=${reportFile ?: ''}",
        "TG_TO_REPORT=${toReport}",
        "TG_TO_GROUP=${toGroup}",
        "TG_KEYBOARD=${keyboard}",
        "TG_EDIT_ID=${editId ?: ''}",
        "TG_STARTER=${resolveUserEmail().id ?: ''}",
    ]) {
        withCredentials([
            string(credentialsId: 'telegram-bot-token', variable: 'TG_TOKEN'),
            string(credentialsId: 'telegram-chat-ids', variable: 'TG_CHATS'),
            string(credentialsId: 'telegram-group-chat-id', variable: 'TG_GROUP'),
            string(credentialsId: 'telegram-user-chats', variable: 'TG_USER_CHATS'),
        ]) {
            sh 'python3 jenkins/telegram_send.py'
        }
    }
}

def telegramEnabled(String title) {
    return title in [
        'UBR CPU Utilization',
        'UBR Channel Connectivity',
        'UBR Performance Throughput',
    ]
}

def notifyBuildStarted(Map cfg) {
    try {
        def title = cfg.subjectPrefix ?: 'UBR build'
        if (!telegramEnabled(title)) {
            return
        }
        def user = resolveUserEmail()
        def seconds = (cfg.expectedSeconds ?: 0) as int
        def stand = (cfg.stand ?: env.TARGET_STAND ?: '').toString()
        def plan = (cfg.plan ?: '').toString()
        if (plan) {
            writeFile file: '.telegram-plan.txt', text: plan
        }
        def lines = [
            "${telegramMark('RUNNING')} <b>${telegramHtml(title)}</b>",
            "<code>RUNNING</code>",
            "",
            "<b>Build</b>",
            telegramHtml(currentBuild.fullDisplayName ?: ''),
            "<b>Started by</b>",
            telegramHtml(user.name),
        ]
        if (stand) {
            lines << "<b>Stand</b>"
            lines << telegramHtml(stand)
        }
        if (plan) {
            lines << "<b>Plan</b>"
            lines << telegramHtml(plan)
        }
        if (seconds > 0) {
            def finish = new Date(new Date().time + (seconds * 1000L))
            lines << "<b>Expected</b>"
            lines << "about ${telegramSpan(seconds)}"
            lines << "<b>Finish</b>"
            lines << "around ${telegramClock(finish)}"
        } else {
            lines << "<b>Expected</b>"
            lines << "varies with what was ticked"
        }
        def link = telegramLink()
        if (link) {
            lines << ""
            lines << link
        }
        telegramDeliver(lines.join('\n'), '', false, true, true, '')
        def messageId = fileExists('.telegram-message-id') ? readFile('.telegram-message-id').trim() : ''
        def remembered = [:]
        if (seconds > 0) {
            remembered.expected_s = seconds
        }
        if (messageId ==~ /[0-9]+/) {
            remembered.tg_msg = messageId
        }
        if (remembered) {
            telegramDescription(remembered)
        }
    } catch (Exception exc) {
        echo "Telegram start notice failed: ${exc.message}"
    }
}

def sendSenaoPipelineTelegram(Map cfg) {
    try {
        def title = cfg.subjectPrefix ?: cfg.reportTitle ?: 'UBR build'
        if (!telegramEnabled(title)) {
            return
        }
        def user = resolveUserEmail()
        def result = currentBuild.currentResult ?: 'UNKNOWN'
        def stand = (env.TARGET_STAND ?: '').toString()
        def tookSeconds = currentBuild.duration ? (int) (currentBuild.duration / 1000L) : 0
        def reportFile = (cfg.reportFile ?: '') as String
        def hasReport = reportFile && fileExists(reportFile)
        def firmware = telegramFirmware(hasReport ? reportFile : '')
        def failure = telegramFailureLine()
        def plan = fileExists('.telegram-plan.txt') ? readFile('.telegram-plan.txt').trim() : ''
        def lines = [
            "${telegramMark(result)} <b>${telegramHtml(title)}</b>",
            "<code>${telegramHtml(result)}</code>",
            "",
            "<b>Build</b>",
            telegramHtml(currentBuild.fullDisplayName ?: ''),
            "<b>Started by</b>",
            telegramHtml(user.name),
        ]
        if (stand) {
            lines << "<b>Stand</b>"
            lines << telegramHtml(stand)
        }
        if (plan) {
            lines << "<b>Plan</b>"
            lines << telegramHtml(plan)
        }
        if (firmware) {
            lines << "<b>Firmware</b>"
            lines << telegramHtml(firmware)
        }
        if (tookSeconds > 0) {
            lines << "<b>Took</b>"
            lines << telegramSpan(tookSeconds)
        }
        if (failure) {
            lines << "<b>Error</b>"
            lines << telegramHtml(failure)
        }
        def link = telegramLink()
        if (link) {
            lines << ""
            lines << link
        }
        def full = lines.join('\n')
        telegramDeliver(full, hasReport ? reportFile : '', true, true, true, telegramMessageId())
        def remembered = [:]
        if (firmware) {
            remembered.fw = firmware
        }
        if (remembered) {
            telegramDescription(remembered)
        }
    } catch (Exception exc) {
        echo "Telegram notification failed: ${exc.message}"
    }
}

return this
