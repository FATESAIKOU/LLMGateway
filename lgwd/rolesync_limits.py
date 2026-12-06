"""role-sync 腳本與 timer 共用的時限常數（#417；design C-5）。

只放常數、不 import 其他模組，讓 ``ops-scripts/role-sync`` 與 ``lgwd/rolesync.py``
都能引用而不循環。
"""

# 單次 gh 抓取的上限（秒）。輪換表與名冊各抓一次，timer 預設上限由它導出。
FETCH_TIMEOUT = 60
