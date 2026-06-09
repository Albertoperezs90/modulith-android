package com.example.p1.b

import com.example.p1.a.Holder

fun consume(holder: Holder) {
    // touches Holder but never imports Payload directly
    holder.payload?.x?.let { println(it) }
}
