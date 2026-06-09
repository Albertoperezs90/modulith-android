package com.example.p3.b

import com.example.p3.a.DataModule

// :moduleB consumes the @Module class, not the @Factory function or the Api interface.
fun appModules() = listOf(DataModule())
