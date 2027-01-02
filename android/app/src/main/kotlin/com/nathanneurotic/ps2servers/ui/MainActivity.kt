package com.nathanneurotic.ps2servers.ui

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.view.Gravity
import android.view.View
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.ImageButton
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.GravityCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.widget.ImageViewCompat
import androidx.drawerlayout.widget.DrawerLayout
import com.google.android.material.appbar.MaterialToolbar
import com.google.android.material.bottomnavigation.BottomNavigationView
import com.google.android.material.button.MaterialButton
import com.google.android.material.card.MaterialCardView
import com.google.android.material.navigation.NavigationView
import com.google.android.material.switchmaterial.SwitchMaterial
import com.nathanneurotic.ps2servers.R
import com.nathanneurotic.ps2servers.config.LauncherConfig
import com.nathanneurotic.ps2servers.net.MobileInternetHelper
import com.nathanneurotic.ps2servers.net.NetworkAddressCandidate
import com.nathanneurotic.ps2servers.net.NetworkAddressHelper
import com.nathanneurotic.ps2servers.net.OplHintFormatter
import com.nathanneurotic.ps2servers.net.RiptOplProfileFormatter
import com.nathanneurotic.ps2servers.servers.RetroAchievementsEngine
import com.nathanneurotic.ps2servers.service.AndroidSafBridge
import com.nathanneurotic.ps2servers.service.Ps2ServerService
import com.nathanneurotic.ps2servers.service.ServerCoordinator
import com.nathanneurotic.ps2servers.service.ServerStatusSnapshot
import com.nathanneurotic.ps2servers.update.AppUpdater
import java.io.File
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    companion object {
        private const val STATE_PENDING_STORAGE_OP = "pending_storage_op"
        private const val STORAGE_OP_CHECK_FOLDER = "check_folder"
        private const val STORAGE_OP_START_PREFIX = "start:"
    }

    private enum class Page(val subtitle: String, val navMenuId: Int?) {
        SERVERS("Game Servers", R.id.nav_servers),
        NETWORK("Network & Mobile Data", R.id.nav_network),
        STORAGE("Storage & Images", R.id.nav_storage),
        TERMINAL("Activity Terminal", R.id.nav_terminal),
        GUIDE("Setup Guide & RiptOPL", null),
        ABOUT("About & Credits", null)
    }

    private var serverService: Ps2ServerService? = null
    private var serviceBound = false
    private lateinit var localCoordinator: ServerCoordinator
    private val bgExecutor = Executors.newSingleThreadExecutor()
    /** The progress dialog this activity shows while [UpdateSession] downloads. */
    private var updateDialog: AlertDialog? = null
    private var updateBar: ProgressBar? = null

    private lateinit var drawerLayout: DrawerLayout
    private lateinit var navigationView: NavigationView
    private lateinit var topToolbar: MaterialToolbar
    private lateinit var toolbarSubtitle: TextView
    private lateinit var bottomNav: BottomNavigationView

    private lateinit var globalStatusDot: View
    private lateinit var activeIpBanner: TextView
    private lateinit var chipDeviceIp: View
    private lateinit var chipDeviceIpText: TextView
    private lateinit var btnQuickStopAll: MaterialButton

    private lateinit var pageServers: View
    private lateinit var pageNetwork: View
    private lateinit var pageStorage: View
    private lateinit var pageTerminal: View
    private lateinit var pageGuide: View
    private lateinit var pageAbout: View
    private var currentPage = Page.SERVERS

    private lateinit var serversStorageQuickText: TextView
    private lateinit var recommendedServersContainer: LinearLayout
    private lateinit var extraServersContainer: LinearLayout
    private lateinit var recommendedBadge: TextView
    private lateinit var extraBadge: TextView

    private lateinit var ipSpinner: Spinner
    private lateinit var customIpInput: EditText
    private lateinit var mobileInternetStatusText: TextView
    private lateinit var customPs2DnsInput: EditText
    private lateinit var mobileNatSwitch: SwitchMaterial
    private lateinit var natLanIfaceInput: EditText
    private lateinit var natCellIfaceInput: EditText

    private lateinit var rootSummaryText: TextView
    private lateinit var fallbackPathInput: EditText

    private lateinit var logCountBadge: TextView
    private lateinit var checkAutoScrollLogs: CheckBox
    private lateinit var logTextView: TextView
    private lateinit var logScrollView: ScrollView

    private lateinit var riptoplServerSpinner: Spinner
    private lateinit var riptoplPreviewText: TextView

    private data class PendingServiceCommand(
        val promoteFirst: Boolean,
        val work: (Ps2ServerService) -> Unit
    )

    private var detectedCandidates: List<NetworkAddressCandidate> = emptyList()
    private val expandedServerSettings = HashSet<String>()
    private val cardViews = LinkedHashMap<String, CardRefs>()
    private val pendingServiceActions = ArrayList<PendingServiceCommand>()
    private var pendingStorageOp: String? = null
    private var updatingUi = false
    private var selectedRiptoplKey = "smbv1"

    private val recommendedKeys = listOf("udpfs", "smbv1", "smbv2", "smbv3")
    private val extraKeys = listOf("http", "nfs", "udpbd", "retroachievements")
    private val riptoplKeys = listOf("smbv1", "udpfs", "http", "udpbd", "smbv2", "smbv3")

    private data class CardRefs(
        val card: MaterialCardView,
        val switchControl: SwitchMaterial,
        val portBadge: TextView,
        val hintText: TextView,
        val redirectBadge: TextView,
        val settingsChevron: ImageView,
        val settingsBody: LinearLayout
    )

    private val coordinator: ServerCoordinator
        get() = serverService?.coordinator ?: localCoordinator

    private val serviceListener = object : ServerCoordinator.Listener {
        override fun onStateChanged() {
            runOnUiThread { refreshUi() }
        }

        override fun onLogAppended(line: String) {
            runOnUiThread { appendLogToView() }
        }
    }

    private val serviceConnection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, service: IBinder?) {
            val binder = service as? Ps2ServerService.LocalBinder ?: return
            localCoordinator.removeListener(serviceListener)
            serverService = binder.service
            serviceBound = true
            binder.service.coordinator.addListener(serviceListener)
            val queued = pendingServiceActions.toList()
            pendingServiceActions.clear()
            for (cmd in queued) {
                bgExecutor.execute {
                    try {
                        cmd.work(binder.service)
                    } finally {
                        if (cmd.promoteFirst) {
                            binder.service.releasePendingStart()
                        }
                    }
                }
            }
            refreshUi()
            appendLogToView()
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            serverService = null
            serviceBound = false
        }
    }

    private val safTreePicker = registerForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri == null) return@registerForActivityResult
        AndroidSafBridge.persistTreePermission(this, uri, wantWrite = true)
        coordinator.updateTopLevel("android_saf_tree_uri", uri.toString())
        coordinator.appendLog("Selected SAF Games Folder: $uri")
        refreshUi()
    }

    private val udpbdImagePicker = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri == null) return@registerForActivityResult
        AndroidSafBridge.persistDocumentPermission(this, uri, wantWrite = true)
        coordinator.updateTopLevel("android_udpbd_image_uri", uri.toString())
        coordinator.updateTopLevel("android_udpbd_mode", "image_file")
        coordinator.appendLog("Selected UDPBD raw image: $uri")
        rebuildServerCards()
        refreshUi()
    }

    private val storagePermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        val op = pendingStorageOp ?: return@registerForActivityResult
        pendingStorageOp = null
        handleStorageOpResult(op, granted = results.isNotEmpty() && results.values.all { it })
    }

    private val notificationPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (!granted) {
            Toast.makeText(
                this,
                "Notification permission keeps servers visible when backgrounded.",
                Toast.LENGTH_LONG
            ).show()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        pendingStorageOp = savedInstanceState?.getString(STATE_PENDING_STORAGE_OP)
        setContentView(R.layout.activity_main)

        localCoordinator = ServerCoordinator(
            configFile = ServerCoordinator.defaultConfigFile(applicationContext),
            safBridge = AndroidSafBridge(applicationContext),
            raEngineFile = File(applicationInfo.nativeLibraryDir, RetroAchievementsEngine.BINARY_NAME),
            raProfileDir = File(filesDir, "retroachievements"),
            processId = android.os.Process.myPid()
        )
        localCoordinator.addListener(serviceListener)

        bindViews()
        setupWindowInsets()
        setupNavigation()
        setupCollapsibles()
        bindHeaderControls()
        setupRiptoplGenerator()
        setupAboutVersion()

        rebuildServerCards()
        refreshNetworkChoices()
        switchPage(Page.SERVERS)
        refreshUi()
        appendLogToView()

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                when {
                    drawerLayout.isDrawerOpen(GravityCompat.START) -> {
                        drawerLayout.closeDrawer(GravityCompat.START)
                    }
                    currentPage != Page.SERVERS -> {
                        switchPage(Page.SERVERS)
                    }
                    else -> {
                        isEnabled = false
                        onBackPressedDispatcher.onBackPressed()
                    }
                }
            }
        })

        val bindIntent = Intent(this, Ps2ServerService::class.java)
        bindService(bindIntent, serviceConnection, Context.BIND_AUTO_CREATE)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        if (pendingStorageOp != null) {
            outState.putString(STATE_PENDING_STORAGE_OP, pendingStorageOp)
        }
    }

    override fun onResume() {
        super.onResume()
        UpdateSession.host = this
        resumeUpdate()
    }

    override fun onPause() {
        if (UpdateSession.host === this) UpdateSession.host = null
        updateDialog?.dismiss()
        updateDialog = null
        updateBar = null
        super.onPause()
    }

    override fun onDestroy() {
        localCoordinator.removeListener(serviceListener)
        serverService?.coordinator?.removeListener(serviceListener)
        val remaining = pendingServiceActions.toList()
        pendingServiceActions.clear()
        for (cmd in remaining) {
            if (cmd.promoteFirst) {
                Ps2ServerService.discardPendingStart()
            }
        }
        if (isFinishing) {
            pendingStorageOp = null
        }
        if (serviceBound) {
            unbindService(serviceConnection)
            serviceBound = false
        }
        bgExecutor.shutdown()
        super.onDestroy()
    }

    private fun bindViews() {
        drawerLayout = findViewById(R.id.drawerLayout)
        navigationView = findViewById(R.id.navigationView)
        topToolbar = findViewById(R.id.topToolbar)
        toolbarSubtitle = findViewById(R.id.textToolbarSubtitle)
        bottomNav = findViewById(R.id.bottomNav)

        globalStatusDot = findViewById(R.id.viewGlobalStatusDot)
        activeIpBanner = findViewById(R.id.textActiveIpBanner)
        chipDeviceIp = findViewById(R.id.chipDeviceIp)
        chipDeviceIpText = findViewById(R.id.textChipDeviceIp)
        btnQuickStopAll = findViewById(R.id.btnQuickStopAll)

        pageServers = findViewById(R.id.pageServers)
        pageNetwork = findViewById(R.id.pageNetwork)
        pageStorage = findViewById(R.id.pageStorage)
        LibraryPanel(this) {
            coordinator.resolveVfsRoot(null, readOnly = true, strictWindowsNames = false)
        }.bind()
        pageTerminal = findViewById(R.id.pageTerminal)
        pageGuide = findViewById(R.id.pageGuide)
        pageAbout = findViewById(R.id.pageAbout)

        serversStorageQuickText = findViewById(R.id.textServersStorageQuick)
        recommendedServersContainer = findViewById(R.id.containerRecommendedServers)
        extraServersContainer = findViewById(R.id.containerExtraServers)
        recommendedBadge = findViewById(R.id.textRecommendedBadge)
        extraBadge = findViewById(R.id.textExtraBadge)

        ipSpinner = findViewById(R.id.spinnerIp)
        customIpInput = findViewById(R.id.editCustomIp)
        mobileInternetStatusText = findViewById(R.id.textMobileInternetStatus)
        customPs2DnsInput = findViewById(R.id.editCustomPs2Dns)
        mobileNatSwitch = findViewById(R.id.switchMobileNat)
        natLanIfaceInput = findViewById(R.id.editNatLanIface)
        natCellIfaceInput = findViewById(R.id.editNatCellIface)

        rootSummaryText = findViewById(R.id.textRootSummary)
        fallbackPathInput = findViewById(R.id.editFallbackPath)

        logCountBadge = findViewById(R.id.textLogCountBadge)
        checkAutoScrollLogs = findViewById(R.id.checkAutoScrollLogs)
        logTextView = findViewById(R.id.textLogs)
        logScrollView = findViewById(R.id.scrollLogs)

        riptoplServerSpinner = findViewById(R.id.spinnerRiptoplServer)
        riptoplPreviewText = findViewById(R.id.textRiptoplPreview)
    }

    private fun setupNavigation() {
        topToolbar.setNavigationOnClickListener {
            drawerLayout.openDrawer(GravityCompat.START)
        }
        topToolbar.setOnMenuItemClickListener { item ->
            when (item.itemId) {
                R.id.action_riptopl_export -> {
                    switchPage(Page.GUIDE)
                    true
                }
                R.id.action_stop_all -> {
                    stopAllServers()
                    true
                }
                R.id.action_guide -> {
                    switchPage(Page.GUIDE)
                    true
                }
                R.id.action_reset_defaults -> {
                    confirmResetDefaults()
                    true
                }
                R.id.action_about -> {
                    switchPage(Page.ABOUT)
                    true
                }
                else -> false
            }
        }

        bottomNav.setOnItemSelectedListener { item ->
            if (updatingUi) return@setOnItemSelectedListener true
            when (item.itemId) {
                R.id.nav_servers -> switchPage(Page.SERVERS)
                R.id.nav_network -> switchPage(Page.NETWORK)
                R.id.nav_storage -> switchPage(Page.STORAGE)
                R.id.nav_terminal -> switchPage(Page.TERMINAL)
                else -> return@setOnItemSelectedListener false
            }
            true
        }

        navigationView.setNavigationItemSelectedListener { item ->
            drawerLayout.closeDrawer(GravityCompat.START)
            when (item.itemId) {
                R.id.nav_servers -> switchPage(Page.SERVERS)
                R.id.nav_network -> switchPage(Page.NETWORK)
                R.id.nav_storage -> switchPage(Page.STORAGE)
                R.id.nav_terminal -> switchPage(Page.TERMINAL)
                R.id.nav_guide -> switchPage(Page.GUIDE)
                R.id.nav_about -> switchPage(Page.ABOUT)
                R.id.drawer_riptopl_export -> switchPage(Page.GUIDE)
                R.id.drawer_stop_all -> stopAllServers()
                R.id.drawer_reset_defaults -> confirmResetDefaults()
                else -> return@setNavigationItemSelectedListener false
            }
            true
        }
    }

    private fun switchPage(page: Page) {
        currentPage = page
        pageServers.visibility = if (page == Page.SERVERS) View.VISIBLE else View.GONE
        pageNetwork.visibility = if (page == Page.NETWORK) View.VISIBLE else View.GONE
        pageStorage.visibility = if (page == Page.STORAGE) View.VISIBLE else View.GONE
        pageTerminal.visibility = if (page == Page.TERMINAL) View.VISIBLE else View.GONE
        pageGuide.visibility = if (page == Page.GUIDE) View.VISIBLE else View.GONE
        pageAbout.visibility = if (page == Page.ABOUT) View.VISIBLE else View.GONE

        toolbarSubtitle.text = page.subtitle

        val drawerId = when (page) {
            Page.SERVERS -> R.id.nav_servers
            Page.NETWORK -> R.id.nav_network
            Page.STORAGE -> R.id.nav_storage
            Page.TERMINAL -> R.id.nav_terminal
            Page.GUIDE -> R.id.nav_guide
            Page.ABOUT -> R.id.nav_about
        }
        navigationView.setCheckedItem(drawerId)

        if (page.navMenuId != null && bottomNav.selectedItemId != page.navMenuId) {
            val prev = updatingUi
            updatingUi = true
            bottomNav.selectedItemId = page.navMenuId
            updatingUi = prev
        }

        if (page == Page.GUIDE) {
            refreshRiptoplPreview()
        } else if (page == Page.TERMINAL && checkAutoScrollLogs.isChecked) {
            logScrollView.post { logScrollView.fullScroll(View.FOCUS_DOWN) }
        }
    }

    private fun setupCollapsibles() {
        bindCollapsible(
            findViewById(R.id.headerRecommendedServers),
            findViewById(R.id.chevronRecommendedServers),
            recommendedServersContainer,
            initiallyExpanded = true
        )
        bindCollapsible(
            findViewById(R.id.headerExtraServers),
            findViewById(R.id.chevronExtraServers),
            extraServersContainer,
            initiallyExpanded = true
        )
        bindCollapsible(
            findViewById(R.id.headerNetcnfGuide),
            findViewById(R.id.chevronNetcnfGuide),
            findViewById(R.id.bodyNetcnfGuide),
            initiallyExpanded = true
        )
        bindCollapsible(
            findViewById(R.id.headerRootNat),
            findViewById(R.id.chevronRootNat),
            findViewById(R.id.bodyRootNat),
            initiallyExpanded = coordinator.natStatus().active
        )
        bindCollapsible(
            findViewById(R.id.headerFallbackStorage),
            findViewById(R.id.chevronFallbackStorage),
            findViewById(R.id.bodyFallbackStorage),
            initiallyExpanded = true
        )
        bindCollapsible(
            findViewById(R.id.headerStorageStructure),
            findViewById(R.id.chevronStorageStructure),
            findViewById(R.id.bodyStorageStructure),
            initiallyExpanded = false
        )
        bindCollapsible(
            findViewById(R.id.headerGuideWifi),
            findViewById(R.id.chevronGuideWifi),
            findViewById(R.id.bodyGuideWifi),
            initiallyExpanded = true
        )
        bindCollapsible(
            findViewById(R.id.headerGuideUsb),
            findViewById(R.id.chevronGuideUsb),
            findViewById(R.id.bodyGuideUsb),
            initiallyExpanded = false
        )
        bindCollapsible(
            findViewById(R.id.headerGuidePort445),
            findViewById(R.id.chevronGuidePort445),
            findViewById(R.id.bodyGuidePort445),
            initiallyExpanded = false
        )
        bindCollapsible(
            findViewById(R.id.headerGuideOnline),
            findViewById(R.id.chevronGuideOnline),
            findViewById(R.id.bodyGuideOnline),
            initiallyExpanded = false
        )
        bindCollapsible(
            findViewById(R.id.headerGuideProtocols),
            findViewById(R.id.chevronGuideProtocols),
            findViewById(R.id.bodyGuideProtocols),
            initiallyExpanded = false
        )
        bindCollapsible(
            findViewById(R.id.headerAboutCredits),
            findViewById(R.id.chevronAboutCredits),
            findViewById(R.id.bodyAboutCredits),
            initiallyExpanded = false
        )
    }

    private fun bindCollapsible(
        header: View,
        chevron: ImageView,
        body: View,
        initiallyExpanded: Boolean,
        onToggle: ((Boolean) -> Unit)? = null
    ) {
        body.visibility = if (initiallyExpanded) View.VISIBLE else View.GONE
        chevron.rotation = if (initiallyExpanded) 180f else 0f
        header.setOnClickListener {
            val expand = body.visibility != View.VISIBLE
            body.visibility = if (expand) View.VISIBLE else View.GONE
            chevron.animate().rotation(if (expand) 180f else 0f).setDuration(180).start()
            onToggle?.invoke(expand)
        }
    }

    private fun bindHeaderControls() {
        findViewById<Button>(R.id.btnJumpToStorage).setOnClickListener {
            switchPage(Page.STORAGE)
        }
        chipDeviceIp.setOnClickListener {
            val ip = currentDisplayIp(coordinator.snapshotConfig())
            copyToClipboard("PS2 Servers IP", ip)
        }
        chipDeviceIp.setOnLongClickListener {
            switchPage(Page.NETWORK)
            true
        }
        btnQuickStopAll.setOnClickListener {
            stopAllServers()
        }

        findViewById<ImageButton>(R.id.btnRefreshIp).setOnClickListener {
            refreshNetworkChoices()
            refreshUi()
            Toast.makeText(this, "Refreshed network interfaces", Toast.LENGTH_SHORT).show()
        }
        findViewById<Button>(R.id.btnCopyIp).setOnClickListener {
            val ip = currentDisplayIp(coordinator.snapshotConfig())
            copyToClipboard("PS2 Servers IP", ip)
        }
        findViewById<Button>(R.id.btnOpenTetherSettings).setOnClickListener {
            openTetherSettings()
        }
        findViewById<ImageButton>(R.id.btnRefreshInternet).setOnClickListener {
            refreshNetworkChoices()
            refreshUi()
        }
        findViewById<Button>(R.id.btnDnsPresetCloudflare).setOnClickListener {
            customPs2DnsInput.setText("1.1.1.1")
        }
        findViewById<Button>(R.id.btnDnsPresetGoogle).setOnClickListener {
            customPs2DnsInput.setText("8.8.8.8")
        }
        findViewById<Button>(R.id.btnDnsPresetClear).setOnClickListener {
            customPs2DnsInput.setText("")
        }
        findViewById<Button>(R.id.btnCopyNetcnfGuide).setOnClickListener {
            copyToClipboard("PS2 NETCNF Guide", mobileInternetStatusText.text.toString())
        }

        customPs2DnsInput.addTextChangedListener(SimpleAfterTextWatcher { text ->
            if (!updatingUi) {
                coordinator.updateTopLevel("android_ps2_dns", text.trim())
                updateMobileInternetCard(coordinator.snapshotConfig())
            }
        })
        natLanIfaceInput.addTextChangedListener(SimpleAfterTextWatcher { text ->
            if (!updatingUi) {
                coordinator.updateTopLevel("android_nat_lan_iface", text.trim())
            }
        })
        natCellIfaceInput.addTextChangedListener(SimpleAfterTextWatcher { text ->
            if (!updatingUi) {
                coordinator.updateTopLevel("android_nat_cell_iface", text.trim())
            }
        })
        mobileNatSwitch.setOnCheckedChangeListener { _, isChecked ->
            if (!updatingUi) {
                toggleMobileNat(isChecked)
            }
        }
        customIpInput.addTextChangedListener(SimpleAfterTextWatcher { text ->
            if (!updatingUi) {
                val customIp = text.trim()
                if (ipSpinner.selectedItemPosition == detectedCandidates.size) {
                    coordinator.updateTopLevel("ip_custom", true)
                    coordinator.updateTopLevel("ip", customIp)
                }
                updateIpBannerAndHints()
            }
        })

        findViewById<Button>(R.id.btnPickSafFolder).setOnClickListener {
            safTreePicker.launch(null)
        }
        findViewById<Button>(R.id.btnClearSafFolder).setOnClickListener {
            coordinator.updateTopLevel("android_saf_tree_uri", "")
            refreshUi()
        }
        findViewById<Button>(R.id.btnUseAppFolder).setOnClickListener {
            val base = getExternalFilesDir(null) ?: filesDir
            val gamesDir = File(base, "PS2Games")
            gamesDir.mkdirs()
            fallbackPathInput.setText(gamesDir.absolutePath)
            coordinator.updateTopLevel("android_fallback_path", gamesDir.absolutePath)
            refreshUi()
        }
        findViewById<Button>(R.id.btnCheckFolder).setOnClickListener {
            val path = fallbackPathInput.text.toString().trim()
            coordinator.updateTopLevel("android_fallback_path", path)
            val hasSaf = LauncherConfig.asString(coordinator.snapshotConfig()["android_saf_tree_uri"]).trim().isNotEmpty()
            val directPaths = if (hasSaf || path.isEmpty()) emptyList() else listOf(path)
            ensureLegacyStoragePermissionsIfNeeded(
                directPaths = directPaths,
                opToken = STORAGE_OP_CHECK_FOLDER
            )
        }
        fallbackPathInput.addTextChangedListener(SimpleAfterTextWatcher { text ->
            if (!updatingUi) {
                coordinator.updateTopLevel("android_fallback_path", text.trim())
            }
        })

        findViewById<Button>(R.id.btnCopyLogs).setOnClickListener {
            copyToClipboard("PS2 Servers Log", logTextView.text.toString())
        }
        findViewById<Button>(R.id.btnClearLogs).setOnClickListener {
            coordinator.clearLogs()
            appendLogToView()
        }

        findViewById<Button>(R.id.btnCopyRiptoplConfig).setOnClickListener {
            copyToClipboard("RiptOPL Settings", riptoplPreviewText.text.toString())
        }

        findViewById<Button>(R.id.btnOpenGithub).setOnClickListener {
            openExternalUrl("https://github.com/NathanNeurotic/PS2-Servers")
        }
        findViewById<Button>(R.id.btnCheckUpdate).setOnClickListener {
            checkForUpdates()
        }
        findViewById<Button>(R.id.btnOpenReleases).setOnClickListener {
            openExternalUrl("https://github.com/NathanNeurotic/PS2-Servers/releases")
        }
        findViewById<Button>(R.id.btnOpenDocs).setOnClickListener {
            openExternalUrl("https://nathanneurotic.github.io/PS2-Servers/")
        }
        findViewById<Button>(R.id.btnOpenWiki).setOnClickListener {
            openExternalUrl("https://github.com/NathanNeurotic/PS2-Servers/wiki")
        }
        findViewById<Button>(R.id.btnOpenRiptopl).setOnClickListener {
            openExternalUrl("https://github.com/NathanNeurotic/RiptOPL")
        }
    }

    private fun setupWindowInsets() {
        WindowCompat.getInsetsController(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }
        val mainContentRoot = findViewById<View>(R.id.mainContentRoot)
        val topToolbarContainer = findViewById<View>(R.id.topToolbarContainer)
        val navHeaderRoot = navigationView.getHeaderView(0)
        val navHeaderContent = navHeaderRoot?.findViewById<View>(R.id.navHeaderContent)
        val baseHeaderHeightPx = (182 * resources.displayMetrics.density).toInt()
        val baseHeaderPadPx = (16 * resources.displayMetrics.density).toInt()

        ViewCompat.setOnApplyWindowInsetsListener(drawerLayout) { _, insets ->
            val bars = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout()
            )
            mainContentRoot.setPadding(bars.left, 0, bars.right, 0)
            topToolbarContainer.setPadding(0, bars.top, 0, 0)
            if (navHeaderRoot != null) {
                navHeaderRoot.layoutParams = navHeaderRoot.layoutParams?.apply {
                    height = baseHeaderHeightPx + bars.top
                }
                navHeaderContent?.setPadding(
                    baseHeaderPadPx + bars.left,
                    baseHeaderPadPx + bars.top,
                    baseHeaderPadPx,
                    baseHeaderPadPx
                )
            }
            insets
        }
        ViewCompat.requestApplyInsets(drawerLayout)
    }

    private fun setupRiptoplGenerator() {
        val labels = riptoplKeys.map { ServerCoordinator.displayNameFor(it) }
        val adapter = ArrayAdapter(this, R.layout.item_ps2_spinner, labels)
        adapter.setDropDownViewResource(R.layout.item_ps2_spinner_dropdown)
        riptoplServerSpinner.adapter = adapter
        riptoplServerSpinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                selectedRiptoplKey = riptoplKeys.getOrElse(position) { "smbv1" }
                refreshRiptoplPreview()
            }

            override fun onNothingSelected(parent: AdapterView<*>?) = Unit
        }
    }

    private fun setupAboutVersion() {
        val versionName = try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                packageManager.getPackageInfo(
                    packageName,
                    PackageManager.PackageInfoFlags.of(0)
                ).versionName
            } else {
                @Suppress("DEPRECATION")
                packageManager.getPackageInfo(packageName, 0).versionName
            }
        } catch (_: Exception) {
            "1.0.9"
        } ?: "1.0.9"

        findViewById<TextView>(R.id.textAboutVersion).text = "Android Edition · v$versionName"
        val header = navigationView.getHeaderView(0)
        header?.findViewById<TextView>(R.id.drawerVersionText)?.text = "Android Edition · v$versionName"
    }

    private fun openRiptoplForServer(serverKey: String) {
        val idx = riptoplKeys.indexOf(serverKey)
        if (idx >= 0) {
            selectedRiptoplKey = serverKey
            riptoplServerSpinner.setSelection(idx)
        }
        switchPage(Page.GUIDE)
    }

    private fun dispatchToService(promoteFirst: Boolean, work: (Ps2ServerService) -> Unit) {
        if (promoteFirst) {
            Ps2ServerService.acquirePendingStart()
            ensureNotificationPermission()
            val intent = Intent(this, Ps2ServerService::class.java).apply {
                action = Ps2ServerService.ACTION_ENSURE_FOREGROUND
            }
            ContextCompat.startForegroundService(this, intent)
        }
        val svc = serverService
        if (svc != null) {
            bgExecutor.execute {
                try {
                    work(svc)
                } finally {
                    if (promoteFirst) {
                        svc.releasePendingStart()
                    }
                }
            }
        } else {
            pendingServiceActions.add(PendingServiceCommand(promoteFirst, work))
            if (!serviceBound) {
                bindService(Intent(this, Ps2ServerService::class.java), serviceConnection, Context.BIND_AUTO_CREATE)
            }
        }
    }

    private fun refreshRiptoplPreview() {
        val cfg = coordinator.snapshotConfig()
        val snap = coordinator.statuses().firstOrNull { it.key == selectedRiptoplKey }
        val baseSettings = LauncherConfig.readServerSettings(cfg, selectedRiptoplKey)
        val effectiveSettings = if (snap?.running == true && snap.boundPort != null) {
            baseSettings.toMutableMap().apply { put("port", snap.boundPort) }
        } else {
            baseSettings
        }
        val ip = currentDisplayIp(cfg)
        riptoplPreviewText.text = RiptOplProfileFormatter.formatForServer(
            serverKey = selectedRiptoplKey,
            settings = effectiveSettings,
            topCfg = cfg,
            deviceIp = ip,
            usbTethering = currentCandidateIsUsbTether(cfg),
            ncmTethering = currentCandidateIsNcmTether(cfg)
        )
    }

    private fun stopAllServers() {
        dispatchToService(promoteFirst = false) { svc ->
            svc.stopAll()
        }
    }

    private fun confirmResetDefaults() {
        AlertDialog.Builder(this)
            .setTitle("Reset Settings")
            .setMessage("Stop active servers and restore desktop-aligned defaults?")
            .setPositiveButton("Reset") { _, _ ->
                dispatchToService(promoteFirst = false) { svc ->
                    svc.resetConfig()
                    runOnUiThread {
                        if (!isFinishing && !isDestroyed) {
                            rebuildServerCards()
                            refreshNetworkChoices()
                            refreshUi()
                        }
                    }
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun refreshNetworkChoices() {
        detectedCandidates = NetworkAddressHelper.detectLanAddresses()
        val labels = detectedCandidates.map { it.summary() }.toMutableList()
        labels.add("Custom IP…")
        val adapter = ArrayAdapter(this, R.layout.item_ps2_spinner, labels)
        adapter.setDropDownViewResource(R.layout.item_ps2_spinner_dropdown)

        val cfg = coordinator.snapshotConfig()
        val savedIp = LauncherConfig.asString(cfg["ip"]).trim()
        val isCustomIp = LauncherConfig.asBool(cfg["ip_custom"], false)

        updatingUi = true
        ipSpinner.adapter = adapter
        val idx = detectedCandidates.indexOfFirst { it.ipv4 == savedIp }
        if (!isCustomIp && idx >= 0) {
            ipSpinner.setSelection(idx)
            customIpInput.setText("")
            customIpInput.visibility = View.GONE
        } else if (isCustomIp || (savedIp.isNotEmpty() && idx < 0)) {
            ipSpinner.setSelection(detectedCandidates.size)
            customIpInput.setText(savedIp)
            customIpInput.visibility = View.VISIBLE
        } else if (detectedCandidates.isNotEmpty()) {
            ipSpinner.setSelection(0)
            customIpInput.setText("")
            customIpInput.visibility = View.GONE
            coordinator.updateTopLevel("ip_custom", false)
            coordinator.updateTopLevel("ip", detectedCandidates[0].ipv4)
        } else {
            ipSpinner.setSelection(0)
            customIpInput.setText(savedIp)
            customIpInput.visibility = View.VISIBLE
        }
        updatingUi = false

        ipSpinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                if (updatingUi) return
                if (position < detectedCandidates.size) {
                    customIpInput.visibility = View.GONE
                    coordinator.updateTopLevel("ip_custom", false)
                    coordinator.updateTopLevel("ip", detectedCandidates[position].ipv4)
                } else {
                    customIpInput.visibility = View.VISIBLE
                    coordinator.updateTopLevel("ip_custom", true)
                    coordinator.updateTopLevel("ip", customIpInput.text.toString().trim())
                }
                updateIpBannerAndHints()
            }

            override fun onNothingSelected(parent: AdapterView<*>?) = Unit
        }
    }

    private fun currentDisplayIp(cfg: Map<String, Any?>): String {
        val chosen = LauncherConfig.asString(cfg["ip"]).trim()
        if (chosen.isNotEmpty()) return chosen
        return detectedCandidates.firstOrNull()?.ipv4 ?: "0.0.0.0"
    }

    private fun currentCandidateIsUsbTether(cfg: Map<String, Any?>): Boolean {
        val ip = currentDisplayIp(cfg)
        val matched = detectedCandidates.firstOrNull { it.ipv4 == ip } ?: return false
        return NetworkAddressHelper.isUsbTetheringInterface(matched.interfaceName)
    }

    private fun currentCandidateIsNcmTether(cfg: Map<String, Any?>): Boolean {
        val ip = currentDisplayIp(cfg)
        val matched = detectedCandidates.firstOrNull { it.ipv4 == ip } ?: return false
        return NetworkAddressHelper.isNcmTetheringInterface(matched.interfaceName)
    }

    private fun rebuildServerCards() {
        recommendedServersContainer.removeAllViews()
        extraServersContainer.removeAllViews()
        cardViews.clear()
        val cfg = coordinator.snapshotConfig()

        for (serverKey in LauncherConfig.SERVER_KEYS) {
            val targetContainer = if (recommendedKeys.contains(serverKey)) {
                recommendedServersContainer
            } else {
                extraServersContainer
            }
            addServerCard(serverKey, cfg, targetContainer)
        }
    }

    private fun addServerCard(
        serverKey: String,
        cfg: Map<String, Any?>,
        targetContainer: LinearLayout
    ) {
        val card = MaterialCardView(this).apply {
            radius = dp(12).toFloat()
            cardElevation = 0f
            setCardBackgroundColor(ContextCompat.getColor(context, R.color.ps2_panel))
            strokeWidth = dp(1)
            strokeColor = ContextCompat.getColor(context, R.color.ps2_edge)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                bottomMargin = dp(10)
            }
        }
        val inner = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(12), dp(12), dp(12))
        }

        // Header Row: Protocol Icon + Title/Subtitle + Port Pill + Switch
        val headerRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val protoIcon = ImageView(this).apply {
            setImageResource(protocolDrawableFor(serverKey))
            scaleType = ImageView.ScaleType.FIT_CENTER
            contentDescription = "${ServerCoordinator.displayNameFor(serverKey)} protocol icon"
            layoutParams = LinearLayout.LayoutParams(dp(50), dp(26)).apply {
                marginEnd = dp(10)
            }
        }
        val titleCol = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        val titleText = TextView(this).apply {
            text = ServerCoordinator.displayNameFor(serverKey)
            textSize = 16f
            setTypeface(null, Typeface.BOLD)
            setTextColor(ContextCompat.getColor(context, R.color.ps2_text))
        }
        val subtitleText = TextView(this).apply {
            text = protocolSubtitleFor(serverKey)
            textSize = 11f
            setTextColor(ContextCompat.getColor(context, R.color.ps2_muted))
        }
        titleCol.addView(titleText)
        titleCol.addView(subtitleText)

        val portBadge = TextView(this).apply {
            textSize = 11f
            setTypeface(null, Typeface.BOLD)
            setPadding(dp(8), dp(4), dp(8), dp(4))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                marginStart = dp(6)
                marginEnd = dp(6)
            }
        }

        val switchControl = SwitchMaterial(this).apply {
            thumbTintList = ContextCompat.getColorStateList(context, R.color.switch_thumb_tint)
            trackTintList = ContextCompat.getColorStateList(context, R.color.switch_track_tint)
            setOnCheckedChangeListener { _, isChecked ->
                if (!updatingUi) {
                    toggleServer(serverKey, isChecked)
                }
            }
        }

        headerRow.addView(protoIcon)
        headerRow.addView(titleCol)
        headerRow.addView(portBadge)
        headerRow.addView(switchControl)
        inner.addView(headerRow)

        val redirectBadge = TextView(this).apply {
            textSize = 11f
            setTextColor(ContextCompat.getColor(context, R.color.ps2_warn))
            setBackgroundResource(R.drawable.bg_warning_box)
            setPadding(dp(10), dp(6), dp(10), dp(6))
            visibility = View.GONE
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                topMargin = dp(8)
            }
        }
        inner.addView(redirectBadge)

        // Console Hint Box with Copy & Optional RiptOPL button
        val hintBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundResource(R.drawable.bg_console_box)
            setPadding(dp(10), dp(8), dp(6), dp(8))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                topMargin = dp(8)
            }
        }
        val hintText = TextView(this).apply {
            textSize = 11.5f
            typeface = Typeface.MONOSPACE
            setTextColor(ContextCompat.getColor(context, R.color.ps2_accent_glow))
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        val copyHintBtn = ImageButton(this).apply {
            setImageResource(R.drawable.ic_copy)
            ImageViewCompat.setImageTintList(
                this,
                ColorStateList.valueOf(ContextCompat.getColor(context, R.color.ps2_accent_glow))
            )
            setBackgroundColor(0)
            contentDescription = "Copy OPL settings hint"
            layoutParams = LinearLayout.LayoutParams(dp(34), dp(34))
            setOnClickListener {
                copyToClipboard("${ServerCoordinator.displayNameFor(serverKey)} OPL Hint", hintText.text.toString())
            }
        }
        hintBar.addView(hintText)
        if (riptoplKeys.contains(serverKey)) {
            val riptoplChip = TextView(this).apply {
                text = "CFG"
                textSize = 10f
                setTypeface(null, Typeface.BOLD)
                setTextColor(ContextCompat.getColor(context, R.color.ps2_accent_glow))
                setBackgroundResource(R.drawable.bg_pill_accent)
                setPadding(dp(7), dp(3), dp(7), dp(3))
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                ).apply {
                    marginStart = dp(4)
                }
                setOnClickListener { openRiptoplForServer(serverKey) }
            }
            hintBar.addView(riptoplChip)
        }
        hintBar.addView(copyHintBtn)
        inner.addView(hintBar)

        // Collapsible Server Settings Accordion
        val isExpanded = expandedServerSettings.contains(serverKey)
        val settingsHeader = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundResource(R.drawable.bg_collapsible_header)
            isClickable = true
            isFocusable = true
            minimumHeight = dp(38)
            setPadding(dp(10), dp(6), dp(8), dp(6))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                topMargin = dp(8)
            }
        }
        val settingsTitle = TextView(this).apply {
            text = "Server Settings"
            textSize = 12f
            setTypeface(null, Typeface.BOLD)
            setTextColor(ContextCompat.getColor(context, R.color.ps2_text))
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        val settingsChevron = ImageView(this).apply {
            setImageResource(R.drawable.ic_chevron_down)
            ImageViewCompat.setImageTintList(
                this,
                ColorStateList.valueOf(ContextCompat.getColor(context, R.color.ps2_muted))
            )
            contentDescription = "Toggle server settings"
            layoutParams = LinearLayout.LayoutParams(dp(18), dp(18))
        }
        settingsHeader.addView(settingsTitle)
        settingsHeader.addView(settingsChevron)
        inner.addView(settingsHeader)

        val settingsBody = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(4), dp(8), dp(4), dp(2))
        }
        populateSettingsControls(serverKey, cfg, settingsBody)
        inner.addView(settingsBody)

        bindCollapsible(settingsHeader, settingsChevron, settingsBody, isExpanded) { expanded ->
            if (expanded) expandedServerSettings.add(serverKey) else expandedServerSettings.remove(serverKey)
        }

        card.addView(inner)
        targetContainer.addView(card)
        cardViews[serverKey] = CardRefs(
            card = card,
            switchControl = switchControl,
            portBadge = portBadge,
            hintText = hintText,
            redirectBadge = redirectBadge,
            settingsChevron = settingsChevron,
            settingsBody = settingsBody
        )
    }

    private fun protocolDrawableFor(serverKey: String): Int = when (serverKey) {
        "udpfs" -> R.drawable.proto_udpfs
        "smbv1", "smbv2", "smbv3" -> R.drawable.proto_smb
        "udpbd" -> R.drawable.proto_udpbd
        "http" -> R.drawable.ic_proto_http
        "nfs" -> R.drawable.ic_proto_nfs
        else -> R.drawable.proto_smb
    }

    private fun protocolSubtitleFor(serverKey: String): String = when (serverKey) {
        "udpfs" -> "Broadcast file & image protocol (RiptOPL / Neutrino)"
        "smbv1" -> "Classic OPL, RiptOPL & POPStarter SMB share"
        "smbv2" -> "Modern SMB 2.0/2.1 share"
        "smbv3" -> "Signed SMB 3.0.2 (Neutrino / Android / PC)"
        "http" -> "Stateless HTTP Range catalog & ISO streaming"
        "nfs" -> "NFSv4 TCP backing store (Neutrino)"
        "udpbd" -> "UDP block device / Virtual exFAT folder"
        "retroachievements" -> "Experimental: softcore achievements for xeRAbora-style loaders"
        else -> "PS2 network server"
    }

    private fun populateSettingsControls(
        serverKey: String,
        cfg: Map<String, Any?>,
        container: LinearLayout
    ) {
        val settings = LauncherConfig.readServerSettings(cfg, serverKey)

        fun addIntField(label: String, settingKey: String, defaultVal: Int) {
            val row = labeledEditRow(
                label = label,
                initial = LauncherConfig.asInt(settings[settingKey], defaultVal).toString(),
                numeric = true
            ) { text ->
                val parsed = text.toIntOrNull()
                if (parsed != null && parsed in 0..65535) {
                    coordinator.updateServerSetting(serverKey, settingKey, parsed)
                    updateIpBannerAndHints()
                }
            }
            container.addView(row)
        }

        fun addTextField(label: String, settingKey: String, defaultVal: String = "") {
            val row = labeledEditRow(
                label = label,
                initial = LauncherConfig.asString(settings[settingKey], defaultVal),
                numeric = false
            ) { text ->
                coordinator.updateServerSetting(serverKey, settingKey, text)
                updateIpBannerAndHints()
            }
            container.addView(row)
        }

        fun addCheckBox(label: String, settingKey: String, defaultVal: Boolean) {
            val cb = CheckBox(this).apply {
                text = label
                textSize = 13f
                setTextColor(ContextCompat.getColor(context, R.color.ps2_text))
                buttonTintList = ContextCompat.getColorStateList(context, R.color.ps2_accent_glow)
                isChecked = LauncherConfig.asBool(settings[settingKey], defaultVal)
                setOnCheckedChangeListener { _, checked ->
                    if (!updatingUi) {
                        coordinator.updateServerSetting(serverKey, settingKey, checked)
                        updateIpBannerAndHints()
                    }
                }
            }
            container.addView(cb)
        }

        when (serverKey) {
            "udpfs" -> {
                addIntField("Control Port", "port", 62966)
                addIntField("Data Port (0=auto)", "data_port", 0)
                container.addView(
                    addSpinnerRow(
                        label = "Protocol Mode",
                        choices = LauncherConfig.PROTOCOL_MODE_CHOICES.map { it.first to it.first },
                        currentValue = LauncherConfig.asString(settings["protocol_mode"], "Auto (recommended)")
                    ) { chosen ->
                        coordinator.updateServerSetting(serverKey, "protocol_mode", chosen)
                    }
                )
                addCheckBox("Enforce Modulo Mode", "enforce_modulo", false)
                addCheckBox("Enable CHD/CSO/ZSO Compression", "enable_compression", true)
                addCheckBox("Read-Only Share", "read_only", false)
                addCheckBox("Verbose Logging", "verbose", false)
                addCheckBox("Session Summary (one line per console in the log)", "session_summary", false)
                addTextField("Bind IP Override", "bind", "")
                addTextField("Disk Image Path (block device, optional)", "block_device", "")
                addTextField("TX Delay (ms)", "tx_delay_ms", "0")
                addTextField("Idle Timeout (seconds)", "peer_timeout", "3600")
            }
            "smbv1" -> {
                addTextField("Share Name", "share_name", "games")
                addIntField("Port (unrooted >= 1024)", "port", 1025)
                addTextField("Username", "username", "guest")
                addTextField("Password", "password", "")
                addCheckBox("Redirect TCP 445 -> Port (requires root)", "port_445_redirect", false)
                addCheckBox("Read-Only Share", "read_only", false)
                addCheckBox("Enable CHD/CSO/ZSO Compression", "enable_compression", false)
                addCheckBox("Verbose Logging", "verbose", false)
                addCheckBox("Session Summary (one line per console in the log)", "session_summary", false)
                addTextField("Bind IP Override", "bind", "")
            }
            "smbv2", "smbv3" -> {
                addTextField("Share Name", "share_name", "games")
                addIntField("Port (unrooted >= 1024)", "port", 1445)
                addTextField("Username", "username", "ps2")
                addTextField("Password", "password", "")
                addCheckBox("Open Share (allow anonymous)", "open_share", false)
                addCheckBox("Redirect TCP 445 -> Port (requires root)", "port_445_redirect", false)
                addCheckBox("Read-Only Share", "read_only", false)
                addCheckBox("Verbose Logging", "verbose", false)
                addCheckBox("Session Summary (one line per console in the log)", "session_summary", false)
                addTextField("Bind IP Override", "bind", "")
            }
            "http" -> {
                addIntField("Port", "port", 1100)
                container.addView(
                    addSpinnerRow(
                        label = "Catalog Profile",
                        choices = LauncherConfig.HTTP_CATALOG_PROFILE_CHOICES.map { it.first to it.first },
                        currentValue = LauncherConfig.asString(
                            settings["catalog_profile"],
                            LauncherConfig.HTTP_CATALOG_PROFILE_CHOICES.first().first
                        )
                    ) { chosen ->
                        coordinator.updateServerSetting(serverKey, "catalog_profile", chosen)
                    }
                )
                addCheckBox("Enable CHD/CSO/ZSO Compression", "enable_compression", true)
                addCheckBox("Recursive Directory Scan", "recursive", false)
                addCheckBox("Verbose Logging", "verbose", false)
                addCheckBox("Session Summary (one line per console in the log)", "session_summary", false)
                addTextField("Bind IP Override", "bind", "")
            }
            "nfs" -> {
                addIntField("Port", "port", 2049)
                addCheckBox("Allow Writes", "allow_writes", false)
                addCheckBox("Verbose Logging", "verbose", true)
                addTextField("Bind IP Override", "bind", "")
            }
            "udpbd" -> {
                val modeChoices = listOf(
                    "virtual_exfat" to "Virtual exFAT from Games Folder (no image needed)",
                    "image_file" to "Raw exFAT Disk Image (.iso / .img)"
                )
                container.addView(
                    addSpinnerRow(
                        label = "Source Mode",
                        choices = modeChoices,
                        currentValue = LauncherConfig.asString(cfg["android_udpbd_mode"], "virtual_exfat")
                    ) { chosen ->
                        coordinator.updateTopLevel("android_udpbd_mode", chosen)
                    }
                )
                val pickImgBtn = MaterialButton(this).apply {
                    text = "Pick Raw Image (SAF)"
                    isAllCaps = false
                    setBackgroundColor(ContextCompat.getColor(context, R.color.ps2_panel_active))
                    setTextColor(ContextCompat.getColor(context, R.color.ps2_accent_glow))
                    setOnClickListener {
                        udpbdImagePicker.launch(arrayOf("*/*"))
                    }
                }
                container.addView(pickImgBtn)
                val currentUri = LauncherConfig.asString(cfg["android_udpbd_image_uri"]).trim()
                if (currentUri.isNotEmpty()) {
                    val uriLabel = TextView(this).apply {
                        text = "SAF Image URI: $currentUri"
                        textSize = 11f
                        setTextColor(ContextCompat.getColor(context, R.color.ps2_muted))
                    }
                    container.addView(uriLabel)
                }
                addTextField("Fallback Raw Image Path", "image_file", "")
                addCheckBox("Read-Only", "read_only", false)
                addCheckBox("Verbose Logging", "verbose", true)
                addCheckBox("Session Summary (one line per console in the log)", "session_summary", false)
            }
            "retroachievements" -> {
                container.addView(TextView(this).apply {
                    text = "Start it, then open the account page to sign in. The page works on this device only. " +
                        "Stop and start again after changing a setting."
                    textSize = 12f
                    setTextColor(ContextCompat.getColor(context, R.color.ps2_muted))
                })
                container.addView(MaterialButton(this).apply {
                    text = "Open Achievement Account"
                    isAllCaps = false
                    setBackgroundColor(ContextCompat.getColor(context, R.color.ps2_panel_active))
                    setTextColor(ContextCompat.getColor(context, R.color.ps2_accent_glow))
                    setOnClickListener {
                        val url = coordinator.retroAchievementsAccountUrl()
                        if (url == null) {
                            Toast.makeText(context, "Start RetroAchievements first.", Toast.LENGTH_SHORT).show()
                        } else {
                            try {
                                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                            } catch (_: Exception) {
                                Toast.makeText(context, "No browser found. Open $url yourself.", Toast.LENGTH_LONG).show()
                            }
                        }
                    }
                })
                addCheckBox("Test achievements without submitting unlocks", "test_mode", false)
                container.addView(
                    addSpinnerRow(
                        label = "Console read support",
                        choices = listOf(
                            "ranl" to "Legacy loader",
                            "ran2" to "xeRAbora 2 / updated RiptOPL"
                        ),
                        currentValue = LauncherConfig.asString(settings["watch_format"], "ranl")
                    ) { chosen ->
                        coordinator.updateServerSetting(serverKey, "watch_format", chosen)
                    }
                )
            }
        }
    }

    private fun labeledEditRow(
        label: String,
        initial: String,
        numeric: Boolean,
        onCommit: (String) -> Unit
    ): View {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(4), 0, dp(4))
        }
        val tv = TextView(this).apply {
            text = label
            textSize = 12.5f
            setTextColor(ContextCompat.getColor(context, R.color.ps2_muted))
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginEnd = dp(8)
            }
        }
        val et = EditText(this).apply {
            setText(initial)
            textSize = 13f
            setTextColor(ContextCompat.getColor(context, R.color.ps2_text))
            setHintTextColor(ContextCompat.getColor(context, R.color.ps2_muted))
            setBackgroundResource(R.drawable.bg_entry_field)
            setPadding(dp(10), dp(7), dp(10), dp(7))
            isSingleLine = true
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            if (numeric) inputType = InputType.TYPE_CLASS_NUMBER
            addTextChangedListener(SimpleAfterTextWatcher { text ->
                if (!updatingUi) onCommit(text)
            })
        }
        row.addView(tv)
        row.addView(et)
        return row
    }

    private fun addSpinnerRow(
        label: String,
        choices: List<Pair<String, String>>,
        currentValue: String,
        onSelect: (String) -> Unit
    ): View {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(4), 0, dp(6))
        }
        val tv = TextView(this).apply {
            text = label
            textSize = 12f
            setTextColor(ContextCompat.getColor(context, R.color.ps2_muted))
            setPadding(0, 0, 0, dp(4))
        }
        val spinner = Spinner(this).apply {
            setBackgroundResource(R.drawable.bg_entry_field)
            minimumHeight = dp(40)
        }
        val labels = choices.map { it.second }
        val adapter = ArrayAdapter(this, R.layout.item_ps2_spinner, labels)
        adapter.setDropDownViewResource(R.layout.item_ps2_spinner_dropdown)
        spinner.adapter = adapter
        val idx = choices.indexOfFirst { it.first == currentValue }.coerceAtLeast(0)
        spinner.setSelection(idx)
        spinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                if (!updatingUi) {
                    onSelect(choices[position].first)
                }
            }

            override fun onNothingSelected(parent: AdapterView<*>?) = Unit
        }
        row.addView(tv)
        row.addView(spinner)
        return row
    }

    private fun dispatchStartOrStopServer(serverKey: String, turnOn: Boolean) {
        dispatchToService(promoteFirst = turnOn) { svc ->
            try {
                if (turnOn) {
                    svc.startServer(serverKey)
                } else {
                    svc.stopServer(serverKey)
                }
            } catch (e: Exception) {
                val msg = "${ServerCoordinator.displayNameFor(serverKey)}: ${e.message ?: e::class.java.simpleName}"
                svc.coordinator.appendLog("Start error -> $msg")
                runOnUiThread {
                    if (!isFinishing && !isDestroyed) {
                        Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
                        refreshUi()
                    }
                }
            }
        }
    }

    private fun toggleServer(serverKey: String, turnOn: Boolean) {
        if (!turnOn) {
            dispatchStartOrStopServer(serverKey, turnOn = false)
            return
        }
        val directPaths = coordinator.configuredDirectPaths(serverKey)
        ensureLegacyStoragePermissionsIfNeeded(
            directPaths = directPaths,
            opToken = "$STORAGE_OP_START_PREFIX$serverKey"
        )
    }

    private fun handleStorageOpResult(op: String, granted: Boolean) {
        when {
            op == STORAGE_OP_CHECK_FOLDER -> {
                if (granted) {
                    val status = coordinator.describeActiveRoot()
                    coordinator.appendLog("Folder check -> $status")
                    Toast.makeText(this, status, Toast.LENGTH_SHORT).show()
                    refreshUi()
                } else {
                    val path = LauncherConfig.asString(coordinator.snapshotConfig()["android_fallback_path"]).trim()
                    val deniedMsg = "Storage permission denied for direct path: $path"
                    coordinator.appendLog("Folder check -> $deniedMsg")
                    Toast.makeText(this, deniedMsg, Toast.LENGTH_LONG).show()
                    refreshUi()
                }
            }
            op.startsWith(STORAGE_OP_START_PREFIX) -> {
                val serverKey = op.removePrefix(STORAGE_OP_START_PREFIX)
                if (serverKey !in LauncherConfig.SERVER_KEYS) return
                if (granted) {
                    dispatchStartOrStopServer(serverKey, turnOn = true)
                } else {
                    val paths = coordinator.configuredDirectPaths(serverKey).joinToString(", ")
                    val msg = "${ServerCoordinator.displayNameFor(serverKey)}: storage permission denied for $paths"
                    coordinator.appendLog("Start error -> $msg")
                    Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
                    refreshUi()
                }
            }
        }
    }

    private fun isAppPrivateStoragePath(path: String): Boolean {
        val canonicalTarget = try {
            File(path).canonicalPath
        } catch (_: Exception) {
            File(path).absolutePath
        }
        val candidates = listOfNotNull(filesDir, getExternalFilesDir(null))
        return candidates.any { base ->
            val baseCanonical = try {
                base.canonicalPath
            } catch (_: Exception) {
                base.absolutePath
            }
            val prefix = if (baseCanonical.endsWith(File.separator)) baseCanonical else baseCanonical + File.separator
            canonicalTarget == baseCanonical || canonicalTarget.startsWith(prefix)
        }
    }

    private fun ensureLegacyStoragePermissionsIfNeeded(
        directPaths: List<String>,
        opToken: String
    ) {
        val externalPaths = directPaths.filter { it.isNotBlank() && !isAppPrivateStoragePath(it) }
        if (externalPaths.isEmpty() ||
            Build.VERSION.SDK_INT < Build.VERSION_CODES.M ||
            Build.VERSION.SDK_INT > Build.VERSION_CODES.S_V2
        ) {
            handleStorageOpResult(opToken, granted = true)
            return
        }
        val needed = ArrayList<String>()
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.READ_EXTERNAL_STORAGE) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            needed.add(Manifest.permission.READ_EXTERNAL_STORAGE)
        }
        if (Build.VERSION.SDK_INT <= Build.VERSION_CODES.Q &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.WRITE_EXTERNAL_STORAGE) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            needed.add(Manifest.permission.WRITE_EXTERNAL_STORAGE)
        }
        if (needed.isEmpty()) {
            handleStorageOpResult(opToken, granted = true)
        } else {
            pendingStorageOp = opToken
            storagePermissionLauncher.launch(needed.toTypedArray())
        }
    }

    private fun ensureNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val granted = ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.POST_NOTIFICATIONS
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) {
                notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }

    private fun openTetherSettings() {
        for (intent in MobileInternetHelper.tetherSettingsIntents()) {
            try {
                startActivity(intent)
                return
            } catch (_: Exception) {
            }
        }
        Toast.makeText(this, "Open Android Settings -> Network & internet -> Hotspot & tethering", Toast.LENGTH_LONG).show()
    }

    private fun toggleMobileNat(turnOn: Boolean) {
        if (!turnOn) {
            dispatchToService(promoteFirst = false) { svc ->
                try {
                    svc.stopMobileNat()
                } catch (e: Exception) {
                    val msg = e.message ?: e::class.java.simpleName
                    svc.coordinator.appendLog("[Mobile Data] $msg")
                    runOnUiThread {
                        if (!isFinishing && !isDestroyed) {
                            Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
                            refreshUi()
                        }
                    }
                }
            }
            return
        }

        val cfg = coordinator.snapshotConfig()
        val preDns = LauncherConfig.asString(cfg["android_ps2_dns"]).trim()
        if (preDns.isNotEmpty() && !MobileInternetHelper.isValidIpv4(preDns)) {
            val msg = "Custom PS2 DNS must be a valid IPv4 address"
            coordinator.appendLog("[Mobile Data] $msg")
            Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
            refreshUi()
            return
        }

        dispatchToService(promoteFirst = true) { svc ->
            try {
                val latestCfg = svc.coordinator.snapshotConfig()
                val dns = LauncherConfig.asString(latestCfg["android_ps2_dns"]).trim()
                if (dns.isNotEmpty() && !MobileInternetHelper.isValidIpv4(dns)) {
                    throw IllegalArgumentException("Custom PS2 DNS must be a valid IPv4 address")
                }
                val tether = MobileInternetHelper.detectTetherSubnets().firstOrNull()
                val cell = MobileInternetHelper.detectCellularUpstream(this)
                val lanIface = LauncherConfig.asString(latestCfg["android_nat_lan_iface"]).trim()
                    .ifEmpty { tether?.interfaceName ?: "eth0" }
                val cellIface = LauncherConfig.asString(latestCfg["android_nat_cell_iface"]).trim()
                    .ifEmpty { cell.interfaceName ?: "rmnet0" }

                val result = svc.startMobileNat(lanIface, cellIface, dns)
                if (!result.active) {
                    runOnUiThread {
                        if (!isFinishing && !isDestroyed) {
                            Toast.makeText(this, result.message, Toast.LENGTH_LONG).show()
                            refreshUi()
                        }
                    }
                }
            } catch (e: Exception) {
                val msg = e.message ?: e::class.java.simpleName
                svc.coordinator.appendLog("[Mobile Data] $msg")
                runOnUiThread {
                    Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
                    refreshUi()
                }
            }
        }
    }

    private fun updateMobileInternetCard(cfg: Map<String, Any?>) {
        val cellular = MobileInternetHelper.detectCellularUpstream(this)
        val tether = MobileInternetHelper.detectTetherSubnets().firstOrNull()
        val customDns = LauncherConfig.asString(cfg["android_ps2_dns"]).trim()
        val natStatus = coordinator.natStatus()
        mobileNatSwitch.isChecked = natStatus.active
        mobileInternetStatusText.text = MobileInternetHelper.formatPs2NetcnfGuide(
            cellular = cellular,
            tether = tether,
            customDns = customDns,
            natStatus = natStatus
        )
    }

    private fun refreshUi() {
        val cfg = coordinator.snapshotConfig()
        val statuses = coordinator.statuses().associateBy { it.key }

        updatingUi = true
        val savedFallback = LauncherConfig.asString(cfg["android_fallback_path"])
        if (fallbackPathInput.text.toString() != savedFallback) {
            fallbackPathInput.setText(savedFallback)
        }
        val savedDns = LauncherConfig.asString(cfg["android_ps2_dns"])
        if (customPs2DnsInput.text.toString() != savedDns) {
            customPs2DnsInput.setText(savedDns)
        }
        val savedLanIface = LauncherConfig.asString(cfg["android_nat_lan_iface"])
        if (natLanIfaceInput.text.toString() != savedLanIface) {
            natLanIfaceInput.setText(savedLanIface)
        }
        val savedCellIface = LauncherConfig.asString(cfg["android_nat_cell_iface"])
        if (natCellIfaceInput.text.toString() != savedCellIface) {
            natCellIfaceInput.setText(savedCellIface)
        }
        val rootDesc = coordinator.describeActiveRoot()
        rootSummaryText.text = rootDesc
        serversStorageQuickText.text = rootDesc

        updateMobileInternetCard(cfg)
        updateCardStatuses(cfg, statuses)
        if (currentPage == Page.GUIDE) {
            refreshRiptoplPreview()
        }
        updatingUi = false
    }

    private fun updateIpBannerAndHints() {
        val cfg = coordinator.snapshotConfig()
        val statuses = coordinator.statuses().associateBy { it.key }
        updatingUi = true
        updateCardStatuses(cfg, statuses)
        if (currentPage == Page.GUIDE) {
            refreshRiptoplPreview()
        }
        updatingUi = false
    }

    private fun updateCardStatuses(
        cfg: Map<String, Any?>,
        statuses: Map<String, ServerStatusSnapshot>
    ) {
        val displayIp = currentDisplayIp(cfg)
        val running = statuses.values.filter { it.running }
        val natActive = coordinator.natStatus().active
        val anyBgWork = running.isNotEmpty() || natActive

        globalStatusDot.setBackgroundResource(if (anyBgWork) R.drawable.bg_dot_ok else R.drawable.bg_dot_idle)
        chipDeviceIpText.text = "IP $displayIp"
        btnQuickStopAll.visibility = if (anyBgWork) View.VISIBLE else View.GONE

        activeIpBanner.text = when {
            running.isNotEmpty() -> {
                val list = running.joinToString(", ") { s ->
                    val p = if (s.redirect445Active) "445->${s.boundPort}" else "${s.boundPort ?: "?"}"
                    "${s.displayName}:$p"
                }
                "${running.size} Active · $list"
            }
            natActive -> "NAT Bridge Active · Ready to serve"
            else -> "All Servers Stopped · Ready"
        }

        val recRunning = recommendedKeys.count { statuses[it]?.running == true }
        val extraRunning = extraKeys.count { statuses[it]?.running == true }
        recommendedBadge.text = "$recRunning/${recommendedKeys.size} active"
        extraBadge.text = "$extraRunning/${extraKeys.size} active"
        recommendedBadge.setTextColor(
            ContextCompat.getColor(this, if (recRunning > 0) R.color.ps2_ok else R.color.ps2_muted)
        )
        extraBadge.setTextColor(
            ContextCompat.getColor(this, if (extraRunning > 0) R.color.ps2_ok else R.color.ps2_muted)
        )

        for (key in LauncherConfig.SERVER_KEYS) {
            val refs = cardViews[key] ?: continue
            val snap = statuses[key]
            val isRunning = snap?.running == true
            val typedSettings = LauncherConfig.readServerSettings(cfg, key)

            refs.switchControl.isChecked = isRunning
            refs.card.strokeColor = ContextCompat.getColor(
                this,
                if (isRunning) R.color.ps2_ok else R.color.ps2_edge
            )

            val defaultPort = when (key) {
                "udpfs" -> 62966
                "smbv1" -> 1025
                "smbv2", "smbv3" -> 1445
                "http" -> 1100
                "nfs" -> 2049
                "udpbd" -> 48573
                "retroachievements" -> 18194
                else -> 0
            }
            val shownPort = snap?.boundPort ?: LauncherConfig.asInt(typedSettings["port"], defaultPort)
            val proto = if (key == "udpfs" || key == "udpbd" || key == "retroachievements") "UDP" else "TCP"
            if (isRunning) {
                refs.portBadge.setBackgroundResource(R.drawable.bg_pill_running)
                refs.portBadge.setTextColor(ContextCompat.getColor(this, R.color.ps2_ok))
                refs.portBadge.text = "● $proto $shownPort"
            } else {
                refs.portBadge.setBackgroundResource(R.drawable.bg_pill_stopped)
                refs.portBadge.setTextColor(ContextCompat.getColor(this, R.color.ps2_muted))
                refs.portBadge.text = "$proto $shownPort"
            }

            if (snap?.redirectMessage != null && isRunning) {
                refs.redirectBadge.visibility = View.VISIBLE
                refs.redirectBadge.text = snap.redirectMessage
            } else {
                refs.redirectBadge.visibility = View.GONE
            }

            refs.hintText.text = OplHintFormatter.formatHint(
                serverKey = key,
                ip = displayIp,
                settings = typedSettings,
                boundPort = snap?.boundPort
            )
        }
    }

    private fun appendLogToView() {
        val lines = coordinator.logsSnapshot()
        logCountBadge.text = "${lines.size} log lines"
        logTextView.text = if (lines.isEmpty()) "No server activity yet." else lines.joinToString("\n")
        if (checkAutoScrollLogs.isChecked) {
            logScrollView.post { logScrollView.fullScroll(View.FOCUS_DOWN) }
        }
    }

    private fun copyToClipboard(label: String, content: String) {
        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        cm.setPrimaryClip(ClipData.newPlainText(label, content))
        Toast.makeText(this, "Copied $label", Toast.LENGTH_SHORT).show()
    }

    // -- About > Check for updates ------------------------------------------ //
    /**
     * Update state that outlives one activity instance: rotating the screen or
     * leaving for the "Install unknown apps" setting recreates MainActivity,
     * and the download (and its result) must carry on into the new one.
     * Only touched on the main thread, except [percent], which the download
     * thread writes.
     */
    private object UpdateSession {
        var host: MainActivity? = null
        var busy = false
        var downloading = false
        var tag = ""
        @Volatile var percent = -1
        /** A finished download not yet shown, because no activity was in front. */
        var outcome: Result<File>? = null
        var page: String = AppUpdater.RELEASES_PAGE
        /** A verified APK waiting for the user to allow installs from this app. */
        var pendingApk: File? = null
    }

    private val mainHandler by lazy { android.os.Handler(android.os.Looper.getMainLooper()) }

    private fun installedVersion(): String = try {
        @Suppress("DEPRECATION")
        packageManager.getPackageInfo(packageName, 0).versionName.orEmpty()
    } catch (_: Exception) {
        ""
    }

    private fun checkForUpdates() {
        if (UpdateSession.busy) return
        UpdateSession.busy = true
        Toast.makeText(this, "Checking for updates...", Toast.LENGTH_SHORT).show()
        Thread({
            val result = try {
                Result.success(AppUpdater.fetchLatest())
            } catch (e: AppUpdater.UpdateException) {
                Result.failure(e)
            }
            mainHandler.post {
                val host = UpdateSession.host
                if (host == null) {
                    UpdateSession.busy = false  // nothing in front to ask; tap again
                    return@post
                }
                host.offerUpdate(result)
            }
        }, "update-check").start()
    }

    private fun offerUpdate(result: Result<AppUpdater.Release>) {
        // The check is over. Nothing is busy while the user decides, so a
        // dialog lost to a rotation cannot leave the button stuck.
        UpdateSession.busy = false
        val release = result.getOrElse {
            showUpdateError(it.message ?: "Update check failed.", null)
            return
        }
        val current = installedVersion()
        if (!AppUpdater.isNewer(release.tag, current)) {
            AlertDialog.Builder(this)
                .setTitle("Check for updates")
                .setMessage("You have the latest version (v$current).")
                .setPositiveButton("OK", null)
                .show()
            return
        }
        AlertDialog.Builder(this)
            .setTitle("Update available")
            .setMessage(
                "PS2 Servers ${release.tag} is available (you have v$current).\n\n" +
                    "Download it now? Android then asks you to install it. " +
                    "Running servers stop while it installs; your settings are kept."
            )
            .setPositiveButton("Download") { _, _ -> downloadUpdate(release) }
            .setNegativeButton("Not now", null)
            .show()
    }

    private fun updateDir(): File? =
        // Android 7+ shares the APK through FileProvider from private cache.
        // Older installers only read file:// paths they can see, so use the
        // app's external cache there.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) File(cacheDir, "updates")
        else externalCacheDir?.let { File(it, "updates") }

    private fun downloadUpdate(release: AppUpdater.Release) {
        if (UpdateSession.busy) return  // another check or download got there first
        UpdateSession.busy = true
        val dir = updateDir()
        if (dir == null) {
            UpdateSession.busy = false
            showUpdateError("No storage is available to save the update to.", release.page)
            return
        }
        UpdateSession.downloading = true
        UpdateSession.tag = release.tag
        UpdateSession.page = release.page
        UpdateSession.percent = -1
        UpdateSession.outcome = null
        showUpdateProgress()
        val dest = File(dir, AppUpdater.APK_ASSET)
        Thread({
            val result = try {
                Result.success(AppUpdater.download(release, dest) { done, total ->
                    if (total > 0) {
                        val percent = (done * 100 / total).toInt()
                        if (percent != UpdateSession.percent) {
                            UpdateSession.percent = percent
                            mainHandler.post { UpdateSession.host?.refreshUpdateProgress() }
                        }
                    }
                })
            } catch (e: AppUpdater.UpdateException) {
                Result.failure(e)
            }
            mainHandler.post {
                UpdateSession.downloading = false
                UpdateSession.outcome = result
                UpdateSession.host?.resumeUpdate()
            }
        }, "update-download").start()
    }

    private fun showUpdateProgress() {
        if (updateDialog != null) return
        val bar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
            isIndeterminate = true
            max = 100
            setPadding(dp(24), dp(16), dp(24), dp(8))
        }
        updateBar = bar
        updateDialog = AlertDialog.Builder(this)
            .setTitle("Downloading ${UpdateSession.tag}")
            .setView(bar)
            .setCancelable(false)
            .show()
        refreshUpdateProgress()
    }

    private fun refreshUpdateProgress() {
        val bar = updateBar ?: return
        val percent = UpdateSession.percent
        if (percent >= 0) {
            bar.isIndeterminate = false
            bar.progress = percent
        }
    }

    /** Picks the update up wherever it stands, in whichever activity is in front. */
    private fun resumeUpdate() {
        if (UpdateSession.downloading) {
            showUpdateProgress()
            return
        }
        val outcome = UpdateSession.outcome
        if (outcome != null) {
            UpdateSession.outcome = null
            UpdateSession.busy = false
            updateDialog?.dismiss()
            updateDialog = null
            updateBar = null
            val apk = outcome.getOrElse {
                showUpdateError(it.message ?: "Download failed.", UpdateSession.page)
                return
            }
            if (canInstallPackages()) {
                launchInstaller(apk)
            } else {
                UpdateSession.pendingApk = apk
                AlertDialog.Builder(this)
                    .setTitle("Allow installing the update")
                    .setMessage(
                        "Android needs your permission for PS2 Servers to install its own " +
                            "update. Turn on \"Allow from this source\", then come back."
                    )
                    .setPositiveButton("Open settings") { _, _ -> openInstallSourceSettings() }
                    .setNegativeButton("Cancel") { _, _ -> UpdateSession.pendingApk = null }
                    .show()
            }
            return
        }
        // Back from "Install unknown apps": carry on if the user allowed it.
        val apk = UpdateSession.pendingApk ?: return
        if (canInstallPackages()) {
            UpdateSession.pendingApk = null
            launchInstaller(apk)
        }
    }

    private fun canInstallPackages(): Boolean =
        Build.VERSION.SDK_INT < Build.VERSION_CODES.O || packageManager.canRequestPackageInstalls()

    private fun openInstallSourceSettings() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        try {
            startActivity(
                Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName"))
            )
        } catch (_: Exception) {
            UpdateSession.pendingApk = null
            showUpdateError("Could not open the install permission settings.", AppUpdater.RELEASES_PAGE)
        }
    }

    private fun launchInstaller(apk: File) {
        val intent = Intent(Intent.ACTION_VIEW)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            val uri = FileProvider.getUriForFile(this, "$packageName.updates", apk)
            intent.setDataAndType(uri, "application/vnd.android.package-archive")
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        } else {
            intent.setDataAndType(Uri.fromFile(apk), "application/vnd.android.package-archive")
        }
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        try {
            startActivity(intent)
        } catch (_: Exception) {
            showUpdateError("No app on this device can install the update.", AppUpdater.RELEASES_PAGE)
        }
    }

    private fun showUpdateError(message: String, page: String?) {
        val builder = AlertDialog.Builder(this)
            .setTitle("Update failed")
            .setMessage("$message\n\nNothing was changed.")
            .setPositiveButton("OK", null)
        if (page != null) {
            builder.setNeutralButton("Releases page") { _, _ -> openExternalUrl(page) }
        }
        builder.show()
    }

    private fun openExternalUrl(url: String) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        } catch (_: Exception) {
            Toast.makeText(this, "No browser app found to open $url", Toast.LENGTH_SHORT).show()
        }
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    private class SimpleAfterTextWatcher(private val onAfter: (String) -> Unit) : TextWatcher {
        override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
        override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
        override fun afterTextChanged(s: Editable?) {
            onAfter(s?.toString().orEmpty())
        }
    }
}
