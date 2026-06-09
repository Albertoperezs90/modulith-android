package com.example.p10.a

data class Domain(val data: Int) {
    val tracking get() = TrackingImpl(this)
}
