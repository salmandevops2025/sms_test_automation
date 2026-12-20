import jenkins.model.*
import hudson.security.*
import jenkins.security.ApiTokenProperty
import org.jenkinsci.plugins.workflow.job.WorkflowJob
import org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition
import hudson.model.ParametersDefinitionProperty
import hudson.model.StringParameterDefinition
import java.nio.file.Files
import java.nio.file.Paths

def instance = Jenkins.getInstanceOrNull()
if (instance == null) {
    return
}

// 1. Enable security with local admin account (never disable security)
def hudsonRealm = new HudsonPrivateSecurityRealm(false)
def adminUser = System.getenv("JENKINS_ADMIN_USER") ?: "admin"
def adminPass = System.getenv("JENKINS_ADMIN_PASSWORD") ?: "SmsAdmin!2026Local"

def user = hudsonRealm.getUser(adminUser)
if (user == null) {
    user = hudsonRealm.createAccount(adminUser, adminPass)
    user.save()
}
instance.setSecurityRealm(hudsonRealm)

def strategy = new FullControlOnceLoggedInAuthorizationStrategy()
strategy.setAllowAnonymousRead(false)
instance.setAuthorizationStrategy(strategy)

// Generate API token for automation if not already saved
def tokenFile = Paths.get("/workspace/SMS_Automation/config/.jenkins_token")
if (!Files.exists(tokenFile)) {
    def apiTokenProp = user.getProperty(ApiTokenProperty.class)
    if (apiTokenProp != null) {
        def result = apiTokenProp.tokenStore.generateNewToken("watchdog-automation")
        user.save()
        Files.writeString(tokenFile, result.plainValue)
    }
}

// 2. Create or update the sms-campaign-validation Pipeline job
def jobName = "sms-campaign-validation"
def existingJob = instance.getItem(jobName)
def pipelineScript = new File("/workspace/SMS_Automation/Jenkinsfile").text

if (existingJob == null) {
    def job = instance.createProject(WorkflowJob.class, jobName)
    job.setDefinition(new CpsFlowDefinition(pipelineScript, true))
    job.setConcurrentBuild(false)
    job.addProperty(new ParametersDefinitionProperty(
        new StringParameterDefinition("CAMPAIGN_DIR", "", "Path to the campaign folder inside input/ (or folder name)")
    ))
    job.save()
} else if (existingJob instanceof WorkflowJob) {
    existingJob.setDefinition(new CpsFlowDefinition(pipelineScript, true))
    existingJob.setConcurrentBuild(false)
    existingJob.save()
}

instance.save()
println("Jenkins initialization complete: security enabled, job '${jobName}' ready.")
