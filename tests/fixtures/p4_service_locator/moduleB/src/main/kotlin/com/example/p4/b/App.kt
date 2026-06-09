package com.example.p4.b

import com.example.p4.a.AppLocator

class Bootstrap(locator: AppLocator) {
    // never names UseCase explicitly — the consumer only knows the
    // locator interface; the candidate UseCase is exposed transitively
    // via locator.useCase.
    init {
        locator.useCase
    }
}
